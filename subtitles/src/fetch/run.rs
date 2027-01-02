//! Una pasada: busca, descarga, alinea y sube lo que falte.

use std::collections::BTreeSet;
use std::ffi::OsString;
use std::fs::{self, Metadata, OpenOptions};
use std::os::unix::fs::MetadataExt;
use std::path::PathBuf;
use std::time::{Duration, Instant};

use base64::prelude::{Engine, BASE64_STANDARD};
use serde::Deserialize;
use serde_json::{json, Value};

use super::aligner::{self, Outcome};
use super::files::{read_json, read_limited, sync_parent, write_atomic};
use super::hooks::Settings;
use super::http::{Http, Method};
use super::jellyfin::{local_url, Item, Jellyfin, ProviderId, Stream, MARK};
use super::journal::{self, record, Level};
use super::metrics::{self, Output, Values};
use super::sources::{self, moviehash, Down, Query, Refusal, Source, Title, Unready};
use super::state::{self, Choice, Key, Loaded, SourceState, State, Status, Uploaded, Video};
use super::{parse_time, Options, Result};

const HOUR: f64 = 3600.0;
const DAY: f64 = 86400.0;
/// Lo añadido hace menos de esto va primero y puede gastar toda la cuota.
const RECENT: f64 = 3.0 * DAY;
/// Un archivo modificado hace menos (o "dentro de" menos) puede estar a medio copiar.
const SETTLING: f64 = 120.0;
/// Lo más que se alarga la pausa de una fuente. Una mayor solo puede venir de un reloj que
/// saltó.
const MAX_PAUSE: f64 = DAY;
const MAX_WAIT_DAYS: u32 = 30;
const DOWNLOADS_PER_SEARCH: u32 = 3;
/// Fallos seguidos de archivos distintos que ya se toman por avería del servicio.
const MAX_FAILURES_IN_A_ROW: u32 = 2;
/// Si Jellyfin acepta las subidas y no las muestra, cada una deja otro archivo: se para.
const MAX_UNSEEN_UPLOADS: u32 = 3;
const UPLOAD_LIMIT: u64 = 4 * 1024 * 1024;
/// Pasado este tiempo no se empiezan vídeos nuevos: quedan para la siguiente pasada.
const PASS_BUDGET: Duration = Duration::from_secs(6 * 3600);
const FIELDS: &str = "Path%2CMediaStreams%2CProviderIds%2CDateCreated";

/// Causas de error que se cuentan.
const ERRORS: [&str; 6] = ["source", "jellyfin", "aligner", "file", "state", "other"];
const PROCESSES: [&str; 2] = ["self", "children"];
/// Los contadores por fuente y sus resultados posibles.
const COUNTERS: [(&str, &[&str]); 4] = [
    ("searches_total", &["found", "empty", "error"]),
    ("downloads_total", &["ok", "error"]),
    (
        "candidates_total",
        &["synchronized", "unsynchronized", "invalid"],
    ),
    ("uploads_total", &["synchronized", "marked", "error"]),
];

fn count_error(values: &mut Values, kind: &str) {
    values.add("errors_total", &[("kind", kind)], 1.0);
}

/// Deja a la vista todo lo que debe estar aunque valga cero: un contador que aparece ya en 1
/// no cuenta como subida.
fn declare(values: &mut Values, sources: &[&str]) {
    for kind in ERRORS {
        values.add("errors_total", &[("kind", kind)], 0.0);
    }
    for result in ["ok", "error"] {
        values.add("passes_total", &[("result", result)], 0.0);
    }
    for source in sources {
        for (name, results) in COUNTERS {
            for result in results {
                values.add(name, &[("source", source), ("result", result)], 0.0);
            }
        }
    }
    for state in ["missing", "waiting", "marked", "synchronized"] {
        values.add("videos", &[("state", state)], 0.0);
    }
    for process in PROCESSES {
        values.add("cpu_seconds_total", &[("process", process)], 0.0);
        values.add("memory_peak_bytes", &[("process", process)], 0.0);
    }
    for gauge in [
        "library_videos",
        "library_videos_with_spanish",
        "align_seconds_total",
        "pass_running",
        "pass_duration_seconds",
        "last_pass_timestamp_seconds",
        "last_success_timestamp_seconds",
    ] {
        values.add(gauge, &[], 0.0);
    }
}

/// Un vídeo de la biblioteca, para contar cómo está.
struct Seen {
    path: String,
    complete: bool,
    marked: bool,
}

#[derive(Deserialize)]
pub struct Account {
    pub username: String,
    pub password: String,
}

/// Un vídeo de Jellyfin que está en una de las carpetas permitidas y listo para mirarlo.
struct Work {
    item: Item,
    path: PathBuf,
    size: u64,
    /// Si es reciente, desde cuándo: por la fecha de Jellyfin o por cuándo se vio.
    recent: Option<f64>,
    /// Cuándo falló algo suyo, si fue la última vez: no puede cortar el paso a los demás.
    failed: Option<f64>,
}

impl Work {
    /// Orden de la pasada: sin nada (recientes y antiguos), solo imagen, marcados
    /// (reintento) y completos.
    fn group(&self) -> u8 {
        let streams = self.item.streams();
        if streams.iter().any(Stream::is_complete) {
            4
        } else if streams.iter().any(Stream::is_marked) {
            3
        } else if streams.iter().any(Stream::is_image_only) {
            2
        } else {
            u8::from(self.recent.is_none())
        }
    }

    /// Dentro de cada grupo, lo más nuevo antes. Los que fallan van al final y por turnos: uno
    /// que falla siempre no deja sin turno a otro que falló una vez.
    fn order(&self, other: &Self) -> std::cmp::Ordering {
        let since = |work: &Self| work.recent.unwrap_or(0.0);
        let failed = |work: &Self| work.failed.unwrap_or(f64::NEG_INFINITY);
        failed(self)
            .total_cmp(&failed(other))
            .then_with(|| self.group().cmp(&other.group()))
            .then_with(|| since(other).total_cmp(&since(self)))
            .then_with(|| self.path.cmp(&other.path))
    }

    /// Puede gastar la reserva. Mejorar un marcado no corre prisa: ya tiene algo.
    fn is_new(&self) -> bool {
        self.recent.is_some() && !self.item.streams().iter().any(Stream::is_marked)
    }

    fn name(&self) -> String {
        self.item.label()
    }
}

/// Una fuente y lo que le ha pasado en esta pasada.
struct Slot<'a> {
    source: Box<dyn Source + 'a>,
    /// Ha fallado: no se insiste.
    down: bool,
    /// Descargas fallidas desde la última que salió bien.
    failures_in_a_row: u32,
    /// Ya se repitió una descarga por sesión caducada.
    relogged: bool,
}

/// Cómo acaba el turno de una fuente con un vídeo.
enum Turn {
    /// No hay que seguir con el vídeo: hay uno fiable o algo impide continuar.
    Stop,
    /// Consultada y sin nada más que pedirle.
    Done,
    /// No puede buscar este vídeo.
    Useless,
    /// Sin cuota: la búsqueda queda a medias y sigue cuando la haya.
    NoQuota,
    /// Caída, en pausa o bloqueada. Tras una descarga que gastó cuota del servidor, el vídeo
    /// no se repite antes de esta hora.
    Down(Option<f64>),
    /// Ha fallado un archivo: se vuelve a intentar a esta hora.
    Retry(f64),
}

struct Pass<'a> {
    settings: &'a Settings,
    jellyfin: Jellyfin<'a>,
    sources: Vec<Slot<'a>>,
    state: State,
    state_file: PathBuf,
    subtitles: PathBuf,
    ffmpeg: PathBuf,
    /// Algo se ha quedado sin buscar por una contraseña rechazada: la pasada falla.
    blocked: bool,
    output: Output,
    /// `None` hasta tener la lista: sin ella se mantienen las cuentas anteriores.
    library: Option<Vec<Seen>>,
    began: Instant,
    /// Procesador gastado en pasadas anteriores, propio y de los hijos.
    cpu: [f64; 2],
    /// Los contadores al empezar, para el resumen de la pasada.
    before: Values,
}

pub fn command(arguments: Vec<OsString>) -> Result<bool> {
    let mut allowed = vec![
        "--jellyfin-url",
        "--state-dir",
        "--account-file",
        "--media-root",
        "--ffmpeg",
    ];
    allowed.push("--metrics-file");
    allowed.extend(sources::OPTIONS);
    let options = Options::parse(arguments, &allowed)?;
    let url = local_url(&options.text("--jellyfin-url")?)?;
    let directory = options.path("--state-dir")?;
    let ffmpeg = options.path("--ffmpeg")?;
    let roots: Vec<PathBuf> = options
        .all("--media-root")
        .filter_map(|r| fs::canonicalize(r).ok())
        .collect();

    // Las credenciales, antes de hablar con nadie.
    let account: Account = read_json(&options.path("--account-file")?)?;

    let subtitles = directory.join("subs");
    if !subtitles.is_dir() {
        fs::create_dir_all(&subtitles)
            .and_then(|()| sync_parent(&subtitles))
            .map_err(|e| format!("no se puede crear la carpeta de estado: {e}"))?;
    }
    // El núcleo suelta el cerrojo si el proceso muere: no quedan bloqueos viejos.
    let lock = OpenOptions::new()
        .create(true)
        .truncate(false)
        .write(true)
        .open(directory.join("lock"))
        .map_err(|e| format!("no se puede crear el cerrojo: {e}"))?;
    if lock.try_lock().is_err() {
        record(
            Level::Info,
            "already_running",
            "ya hay otra pasada en marcha",
            Value::Null,
        );
        return Ok(true);
    }

    let began = Instant::now();
    let settings = Settings::load();
    aligner::limit_process(&settings, settings.pass_limit);
    let mut output = Output::new(options.path("--metrics-file").ok());
    record(
        Level::Info,
        "pass_started",
        "empieza la pasada",
        Value::Null,
    );
    let state_file = directory.join("state.json");
    let mut state = match State::load(&state_file, settings.now())? {
        Loaded::State(state) => state,
        Loaded::SetAside(mut state, aside) => {
            let now = settings.now();
            declare(&mut state.metrics, &[]);
            count_error(&mut state.metrics, "state");
            state
                .metrics
                .add("passes_total", &[("result", "error")], 1.0);
            state.metrics.set("last_pass_timestamp_seconds", &[], now);
            state.save(&state_file)?;
            output.write(&state.metrics);
            // El estado nuevo no sabe nada de lo guardado.
            for file in fs::read_dir(&subtitles).into_iter().flatten().flatten() {
                let _ = fs::remove_file(file.path());
            }
            // Sin saber la cuota gastada, en esta pasada no se descarga nada.
            record(
                Level::Error,
                "state_set_aside",
                &format!(
                    "state.json no se puede leer; se aparta en {} y se empieza de cero en la siguiente pasada",
                    aside.display()
                ),
                Value::Null,
            );
            return Ok(false);
        }
    };
    let http = Http::new(&settings);
    // Cada una lee sus credenciales.
    let sources = sources::configured(&options, &http)?;
    for source in &sources {
        // Unas credenciales nuevas se vuelven a probar.
        let entry = state.sources.entry(source.name().to_owned()).or_default();
        if entry.rejected != source.credentials() {
            entry.rejected = None;
        }
    }
    let jellyfin = Jellyfin::new(&http, url, "jellyfin-subtitles-run");

    let mut pass = Pass {
        settings: &settings,
        jellyfin,
        sources: sources
            .into_iter()
            .map(|source| Slot {
                source,
                down: false,
                failures_in_a_row: 0,
                relogged: false,
            })
            .collect(),
        state,
        state_file,
        subtitles,
        ffmpeg,
        blocked: false,
        output,
        library: None,
        began,
        cpu: [0.0; 2],
        before: Values::default(),
    };
    pass.start()?;
    // La sesión se cierra y lo hecho se guarda también si la pasada falla.
    let result = pass
        .jellyfin
        .login(&account.username, &account.password)
        .inspect_err(|_| count_error(&mut pass.state.metrics, "jellyfin"))
        .and_then(|_| pass.all(&roots));
    pass.jellyfin.logout();
    let success = result.is_ok() && !pass.blocked && !pass.sources.iter().any(|slot| slot.down);
    let saved = pass.finish(success);
    result.and(saved)?;
    Ok(success)
}

impl Pass<'_> {
    fn error(&mut self, kind: &str) {
        count_error(&mut self.state.metrics, kind);
    }

    /// Suma uno a un contador de la fuente `n`.
    fn count(&mut self, n: usize, name: &str, result: &str) {
        let source = self.sources[n].source.name();
        let labels = [("source", source), ("result", result)];
        self.state.metrics.add(name, &labels, 1.0);
    }

    /// Lo mismo para la fuente de un candidato, que puede haber dejado de usarse.
    fn count_for(&mut self, id: &Key, name: &str, result: &str) {
        let labels = [("source", id.source()), ("result", result)];
        self.state.metrics.add(name, &labels, 1.0);
    }

    fn start(&mut self) -> Result<()> {
        let names: Vec<&str> = self.sources.iter().map(|s| s.source.name()).collect();
        declare(&mut self.state.metrics, &names);
        let metrics = &mut self.state.metrics;
        // Quedó a medias: la anterior murió sin poder apuntarlo.
        if metrics.get("pass_running", &[]) == Some(1.0) {
            metrics.add("passes_total", &[("result", "error")], 1.0);
            count_error(metrics, "other");
        }
        metrics.set("pass_running", &[], 1.0);
        for (n, process) in PROCESSES.iter().enumerate() {
            let labels = [("process", *process)];
            self.cpu[n] = metrics.get("cpu_seconds_total", &labels).unwrap_or(0.0);
        }
        self.before = metrics.clone();
        // Un rechazo recordado sigue siendo un error en cada pasada, aunque no se registre.
        for name in names {
            let memory = self.state.sources.get(name);
            if memory.is_some_and(|m| m.rejected.is_some()) {
                count_error(&mut self.state.metrics, "source");
            }
        }
        self.state.save(&self.state_file)?;
        self.publish();
        Ok(())
    }

    /// Cómo está cada vídeo: uno de los cuatro estados, o ninguno si ya tenía español.
    fn count_videos(&mut self) {
        let (mut missing, mut waiting, mut marked, mut synchronized) = (0, 0, 0, 0);
        let mut spanish = 0;
        let Some(library) = &self.library else {
            return;
        };
        for seen in library {
            let video = self.state.get(&seen.path);
            let dismissed = video.is_some_and(|v| v.dismissed);
            let uploaded = video
                .filter(|_| !dismissed)
                .and_then(|v| v.uploaded.as_ref());
            let ours = uploaded.map(|u| u.choice.marked);
            spanish += u32::from(seen.complete || ours == Some(false));
            match ours {
                Some(false) => synchronized += 1,
                _ if seen.complete => {}
                Some(true) => marked += 1,
                None if seen.marked => marked += 1,
                None if video.is_some_and(Video::searched) => waiting += 1,
                None => missing += 1,
            }
        }
        let metrics = &mut self.state.metrics;
        for (state, count) in [
            ("missing", missing),
            ("waiting", waiting),
            ("marked", marked),
            ("synchronized", synchronized),
        ] {
            metrics.set("videos", &[("state", state)], f64::from(count));
        }
        metrics.set("library_videos", &[], library.len() as f64);
        metrics.set("library_videos_with_spanish", &[], f64::from(spanish));
    }

    /// Pone al día las métricas y las escribe.
    fn publish(&mut self) {
        let now = self.settings.now();
        let metrics = &mut self.state.metrics;
        metrics.remove("source_paused");
        metrics.remove("source_quota_remaining");
        for slot in &self.sources {
            let name = slot.source.name();
            let labels = [("source", name)];
            let memory = self.state.sources.get(name);
            let until = memory.map_or(0.0, |m| m.paused_until);
            let paused = slot.down || (until > now && until - now <= MAX_PAUSE);
            metrics.set("source_paused", &labels, f64::from(u8::from(paused)));
            let left = memory.and_then(|m| {
                if now >= m.quota.reset {
                    slot.source.limits().daily
                } else {
                    m.quota.remaining
                }
            });
            if let Some(left) = left {
                metrics.set("source_quota_remaining", &labels, f64::from(left));
            }
        }
        for ((process, usage), before) in PROCESSES.iter().zip(metrics::usage()).zip(self.cpu) {
            let labels = [("process", *process)];
            metrics.set("cpu_seconds_total", &labels, before + usage.cpu);
            metrics.set("memory_peak_bytes", &labels, usage.memory);
        }
        self.output.write(metrics);
        // Si el proceso muere a partir de aquí, que conste como fallida.
        let mut died = metrics.clone();
        died.set("pass_running", &[], 0.0);
        died.add("passes_total", &[("result", "error")], 1.0);
        count_error(&mut died, "other");
        self.output
            .prepare_abort(died, "last_pass_timestamp_seconds");
    }

    /// Apunta cómo ha ido, lo guarda y escribe el resumen.
    fn finish(&mut self, success: bool) -> Result<()> {
        self.count_videos();
        let now = self.settings.now();
        let duration = self.began.elapsed();
        let metrics = &mut self.state.metrics;
        metrics.set("pass_running", &[], 0.0);
        metrics.set("pass_duration_seconds", &[], duration.as_secs_f64());
        metrics.set("last_pass_timestamp_seconds", &[], now);
        if success {
            metrics.set("last_success_timestamp_seconds", &[], now);
        }
        let result = if success { "ok" } else { "error" };
        metrics.add("passes_total", &[("result", result)], 1.0);
        self.publish();
        self.output.disarm();
        let saved = self.state.save(&self.state_file);
        if saved.is_err() {
            self.error("state");
            self.output.write(&self.state.metrics);
        }

        let metrics = &self.state.metrics;
        let added =
            |name, except| (metrics.sum(name, except) - self.before.sum(name, except)) as u64;
        record(
            Level::Info,
            "pass_finished",
            "pasada terminada",
            json!({
                "duration_ms": duration.as_millis() as u64,
                "videos": self.library.as_ref().map_or(0, Vec::len),
                "missing": metrics.get("videos", &[("state", "missing")]).unwrap_or(0.0) as u64,
                "uploaded": added("uploads_total", Some("result=\"error\"")),
                "downloads": added("downloads_total", None),
                "searches": added("searches_total", None),
                "errors": added("errors_total", None),
            }),
        );
        saved
    }

    /// Los vídeos de Jellyfin listos para mirarlos, en orden.
    fn works(&mut self, roots: &[PathBuf]) -> Result<Vec<Work>> {
        let videos = self.jellyfin.videos(FIELDS).inspect_err(|_| {
            // Sin lista no se sabe qué faltaba.
            self.state.mark_away(&BTreeSet::new());
        })?;
        let items: Vec<(Item, Option<PathBuf>)> = videos
            .into_iter()
            // Resuelve "..", enlaces y archivos que ya no están.
            .map(|item| {
                let path = item.path.as_ref().and_then(|p| fs::canonicalize(p).ok());
                (item, path)
            })
            .collect();
        let now = self.settings.now();
        let listed: BTreeSet<&str> = items.iter().filter_map(|i| i.0.path.as_deref()).collect();
        let files: BTreeSet<&str> = items
            .iter()
            .filter_map(|i| i.1.as_ref()?.to_str())
            .collect();
        self.state.mark_away(&files);
        for video in self.state.observe(&listed, &files, now) {
            video.remove_files(&self.subtitles);
        }
        let library = items
            .iter()
            .filter_map(|(item, path)| {
                let path = path.as_ref()?;
                if !roots.iter().any(|root| path.starts_with(root)) || !path.is_file() {
                    return None;
                }
                Some(Seen {
                    path: path.to_str()?.to_owned(),
                    complete: item.streams().iter().any(Stream::is_complete),
                    marked: item.streams().iter().any(Stream::is_marked),
                })
            })
            .collect();
        self.library = Some(library);

        let mut works: Vec<Work> = items
            .into_iter()
            .filter_map(|(item, path)| {
                let path = path?;
                if !roots.iter().any(|root| path.starts_with(root)) || !item.is_analyzed() {
                    return None;
                }
                let metadata = fs::metadata(&path).ok().filter(Metadata::is_file)?;
                let modified = metadata.mtime() as f64 + metadata.mtime_nsec() as f64 / 1e9;
                if (now - modified).abs() < SETTLING {
                    return None;
                }
                let added = item
                    .date_created
                    .as_deref()
                    .and_then(parse_time)
                    .filter(|t| (now - t).abs() < RECENT);
                let first = self
                    .state
                    .first_seen(item.path.as_deref()?)
                    .filter(|t| now - t < RECENT);
                let used = |name: &str| self.sources.iter().any(|s| s.source.name() == name);
                let failed = self
                    .state
                    .get(path.to_str()?)
                    .filter(|video| video.held_back(used))
                    .map(|video| video.failed_at);
                Some(Work {
                    failed,
                    size: metadata.len(),
                    recent: added.into_iter().chain(first).reduce(f64::max),
                    item,
                    path,
                })
            })
            .collect();
        works.sort_by(Work::order);
        Ok(works)
    }

    fn all(&mut self, roots: &[PathBuf]) -> Result<()> {
        let works = self.works(roots).inspect_err(|_| self.error("jellyfin"))?;
        self.count_videos();
        self.publish();
        for work in works {
            if self.began.elapsed() > PASS_BUDGET {
                record(
                    Level::Warn,
                    "pass_budget_exceeded",
                    "la pasada ha durado demasiado; sigue en la siguiente",
                    Value::Null,
                );
                break;
            }
            let Some(key) = work.path.to_str() else {
                continue;
            };
            if let Some(old) = self.state.replaced(key, work.size) {
                old.remove_files(&self.subtitles);
            }
            let mut video = self.state.video(key, work.size);
            let result = self.process(&work, key, &mut video);
            let changed = self.state.put(key, &video);
            if changed {
                self.state
                    .save(&self.state_file)
                    .inspect_err(|_| self.error("state"))?;
                self.count_videos();
                self.publish();
            }
            result?;
        }
        Ok(())
    }

    /// Lo recordado de la fuente `n`.
    fn memory(&mut self, n: usize) -> &mut SourceState {
        let name = self.sources[n].source.name();
        self.state.sources.entry(name.to_owned()).or_default()
    }

    /// La fuente falla: ni en esta pasada ni durante una hora, o lo que pida el servidor, que
    /// si no las pasadas seguidas insistirían sin parar.
    fn pause(&mut self, n: usize, down: Down) {
        self.sources[n].down = true;
        let wait = down.retry_after.map_or(0.0, |s| s as f64);
        let until = self.settings.now() + wait.clamp(HOUR, MAX_PAUSE);
        self.memory(n).paused_until = until;
        self.error("source");
        let name = self.sources[n].source.name();
        record(
            Level::Warn,
            "source_paused",
            &format!("{name} queda en pausa"),
            json!({ "source": name, "until": journal::rfc3339(until) }),
        );
    }

    /// Guarda el estado a mitad de un vídeo, antes de seguir con algo que no se deshace.
    fn checkpoint(&mut self, key: &str, video: &Video) -> Result<()> {
        self.state.put(key, video);
        self.state
            .save(&self.state_file)
            .inspect_err(|_| self.error("state"))
    }

    fn process(&mut self, work: &Work, key: &str, video: &mut Video) -> Result<()> {
        let streams = work.item.streams();
        let marked = streams.iter().any(Stream::is_marked);
        let away = std::mem::take(&mut video.away);
        if streams.iter().any(Stream::is_complete) {
            if let Some(choice) = video.pending.take().filter(|c| !c.marked) {
                video.uploaded = Some(Uploaded {
                    item: work.item.id.clone(),
                    choice,
                });
            }
            return Ok(());
        }
        if let Some(uploaded) = &video.uploaded {
            let missing = !(uploaded.choice.marked && marked);
            if uploaded.item != work.item.id || (away && missing) {
                // Jellyfin lo ha indexado de nuevo (otro identificador, o el vídeo faltó un
                // tiempo) y ha perdido lo subido.
                video.pending = video.pending.take().or(Some(uploaded.choice.clone()));
                video.uploaded = None;
            } else if video.pending.is_none() && missing {
                // Estaba en todas las pasadas: alguien lo ha borrado.
                video.dismissed = true;
            }
        }
        if video.dismissed {
            return Ok(());
        }
        match &video.pending {
            // Ya está: se subió justo antes de morir o tardó en aparecer.
            Some(choice) if choice.marked && marked => {
                let choice = choice.clone();
                video.pending = None;
                video.uploaded = Some(Uploaded {
                    item: work.item.id.clone(),
                    choice,
                });
            }
            Some(_) if video.upload_after > self.settings.now() => return Ok(()),
            Some(_) => return self.upload(work, video),
            None => {}
        }
        if video.next > self.settings.now() {
            return Ok(());
        }
        self.search(work, key, video)?;
        if video.pending.is_some() {
            self.checkpoint(key, video)?;
            self.upload(work, video)?;
        }
        Ok(())
    }

    /// Si a la fuente le queda cuota para este vídeo. Lo antiguo deja una reserva para lo
    /// nuevo; con un total diario pequeño, la mitad, para que no quede bloqueado.
    fn quota_allows(&mut self, n: usize, new: bool) -> bool {
        let now = self.settings.now();
        let limits = self.sources[n].source.limits();
        let quota = &mut self.memory(n).quota;
        // Si el reloj ha saltado hacia atrás, el reinicio guardado queda demasiado lejos: se
        // acerca a un día, sin dar por recuperado lo gastado.
        if now < quota.asked {
            quota.reset = quota.reset.min(now + DAY);
            quota.asked = now;
        }
        if now >= quota.reset {
            quota.remaining = limits.daily;
        } else if let (Some(daily), Some(before), Some(left)) =
            (limits.daily, quota.allowed, quota.remaining)
        {
            // Si una versión nueva cambia el tope propio, vale desde ya; lo gastado cuenta.
            quota.remaining = Some(daily.saturating_sub(before.saturating_sub(left)));
        }
        quota.allowed = limits.daily.or(quota.allowed);
        let reserve = match quota.allowed {
            Some(allowed) if allowed <= limits.reserve => allowed / 2,
            _ => limits.reserve,
        };
        quota
            .remaining
            .is_none_or(|left| left > if new { 0 } else { reserve })
    }

    fn wait(&self, video: &Video) -> f64 {
        let days = (1 << video.rounds.min(5)).min(MAX_WAIT_DAYS);
        self.settings.now() + f64::from(days) * DAY
    }

    /// Algo de este vídeo no se puede hacer: espera, cada vez más, sin parar a los demás.
    fn postpone(&self, video: &mut Video) {
        video.next = self.wait(video);
        video.rounds = video.rounds.saturating_add(1);
    }

    /// Igual para las subidas, que empiezan en una hora y no gastan cuota.
    fn delay_upload(&self, video: &mut Video) {
        let hours = f64::from(1u32 << video.upload_failures.min(9));
        video.upload_after = self.settings.now() + hours * HOUR;
        video.upload_failures = video.upload_failures.saturating_add(1);
    }

    /// Busca un subtítulo fiable en las fuentes, por orden; si no lo hay en ninguna, deja
    /// elegido el mejor de todos para marcarlo.
    fn search(&mut self, work: &Work, key: &str, video: &mut Video) -> Result<()> {
        // Primero, lo descargado que quedó sin alinear.
        let raw: Vec<Key> = video
            .candidates
            .iter()
            .filter(|c| c.1.status == Status::Raw)
            .map(|c| c.0.clone())
            .collect();
        for candidate in raw {
            if self.align(work, key, video, &candidate)? {
                return Ok(());
            }
        }
        let now = self.settings.now();
        let longest = f64::from(MAX_WAIT_DAYS) * DAY;
        // Les toca otra vez a las que ya habían terminado.
        if video.round_end != 0.0 && (now >= video.round_end || video.round_end - now > longest) {
            video.progress.clear();
            video.round_end = 0.0;
        }
        let mut query = None;
        let (mut answered, mut down, mut no_quota) = (false, false, false);
        // No repetir el vídeo antes de esta hora.
        let mut hold: Option<f64> = None;
        let mut own_failure = false;
        for n in 0..self.sources.len() {
            let name = self.sources[n].source.name();
            if video.progress.get(name).is_some_and(|p| p.done) {
                answered = true;
                continue;
            }
            match self.consult(n, work, key, video, &mut query)? {
                Turn::Stop => return Ok(()),
                Turn::Done => {
                    answered = true;
                    video.progress.entry(name.to_owned()).or_default().done = true;
                }
                Turn::Useless => {}
                Turn::NoQuota => no_quota = true,
                Turn::Down(until) => {
                    down = true;
                    hold = hold.into_iter().chain(until).reduce(f64::max);
                }
                Turn::Retry(at) => {
                    own_failure = true;
                    hold = hold.into_iter().chain([at]).reduce(f64::max);
                }
            }
        }
        if let Some(at) = hold {
            // Con una fuente pendiente, en un día como mucho.
            video.next = if down { at.min(now + DAY) } else { at };
        }
        if own_failure || no_quota || !answered {
            return Ok(());
        }
        let nothing = video.candidates.is_empty() && video.uploaded.is_none();
        if nothing && !video.without_candidates {
            record(
                Level::Info,
                "video_without_candidates",
                &format!("no hay subtítulos para «{}»", work.name()),
                json!({ "video": work.name() }),
            );
        }
        video.without_candidates = nothing;
        self.choose_marked(work, video);
        if !down {
            // La búsqueda ha terminado. Si ya se contó la espera, se respeta.
            if video.round_end > now {
                video.next = video.round_end;
            } else {
                self.postpone(video);
            }
            video.round_end = 0.0;
            video.progress.clear();
        } else if video.round_end == 0.0 {
            // Queda alguna: las que han terminado esperan su turno, y la pendiente no.
            video.round_end = self.wait(video);
            video.rounds = video.rounds.saturating_add(1);
        }
        Ok(())
    }

    /// Prueba los candidatos de la fuente `n`. `query` se prepara la primera vez que hace
    /// falta.
    fn consult(
        &mut self,
        n: usize,
        work: &Work,
        key: &str,
        video: &mut Video,
        query: &mut Option<Query>,
    ) -> Result<Turn> {
        let name = self.sources[n].source.name();
        let now = self.settings.now();
        let paused_until = self.memory(n).paused_until;
        if self.sources[n].down || (paused_until > now && paused_until - now <= MAX_PAUSE) {
            return Ok(Turn::Down(None));
        }
        // Ya se registró al rechazarla, y `start` la cuenta como error.
        if self.memory(n).rejected.is_some() {
            self.blocked = true;
            return Ok(Turn::Down(None));
        }
        if !self.quota_allows(n, work.is_new()) {
            return Ok(Turn::NoQuota);
        }
        if query.is_none() {
            *query = self.query(work, video)?;
        }
        let Some(query) = query else {
            return Ok(Turn::Stop);
        };
        let found = self.sources[n].source.search(query);
        if found.is_err() {
            video.search_failed.insert(name.to_owned());
            video.failed_at = now;
        } else {
            video.search_failed.remove(name);
        }
        let result = match &found {
            Ok(Some(found)) => {
                record(
                    Level::Info,
                    "search_finished",
                    &format!("buscado «{}» en {name}", work.name()),
                    json!({ "source": name, "video": work.name(), "candidates": found.len() }),
                );
                Some(if found.is_empty() { "empty" } else { "found" })
            }
            Ok(None) => None,
            Err(_) => Some("error"),
        };
        if let Some(result) = result {
            self.count(n, "searches_total", result);
        }
        let mut found = match found {
            Ok(Some(found)) => found,
            Ok(None) => return Ok(Turn::Useless),
            Err(down) => {
                self.pause(n, down);
                return Ok(Turn::Down(None));
            }
        };
        found.retain(|c| {
            let id = Key::new(name, &c.id);
            let failures = video.failures(&id);
            !video.candidates.contains_key(&id) && !failures.discarded()
        });
        // El que ha fallado deja pasar a los demás antes de volver a probarse.
        found.sort_by_key(|c| (c.last_resort, video.failures(&Key::new(name, &c.id)).total));
        for candidate in found {
            if video
                .progress
                .get(name)
                .is_some_and(|p| p.downloads >= DOWNLOADS_PER_SEARCH)
            {
                break;
            }
            if !self.quota_allows(n, work.is_new()) {
                return Ok(Turn::NoQuota);
            }
            let id = Key::new(name, &candidate.id);
            if let Some(turn) = self.download(n, work, key, video, &candidate, &id)? {
                return Ok(turn);
            }
            let saved = video.candidates.get(&id);
            if saved.is_some_and(|c| c.status == Status::Raw)
                && self.align(work, key, video, &id)?
            {
                return Ok(Turn::Stop);
            }
        }
        Ok(Turn::Done)
    }

    /// Lo que se sabe del vídeo para buscarlo. `None` si no se puede.
    fn query(&mut self, work: &Work, video: &mut Video) -> Result<Option<Query>> {
        let hash = match moviehash(&work.path) {
            Ok(hash) => hash,
            Err(e) => {
                self.error("file");
                record(
                    Level::Error,
                    "video_unreadable",
                    &format!("no se puede leer «{}»", work.name()),
                    json!({ "video": work.name(), "error": e.to_string() }),
                );
                self.postpone(video);
                return Ok(None);
            }
        };
        let item = &work.item;
        let title = if item.kind == "Episode" {
            // De un episodio solo sirve el identificador de la serie.
            let series = match &item.series_id {
                // La espera, también si el fallo es general: uno que se repita con esta
                // serie no puede cortar todas las pasadas.
                Some(id) => match self.jellyfin.item(id, "ProviderIds") {
                    Ok(Ok(series)) => series,
                    Ok(Err(e)) => {
                        self.error("jellyfin");
                        record(
                            Level::Error,
                            "jellyfin_error",
                            &format!("no se puede consultar «{}»", work.name()),
                            json!({ "video": work.name(), "error": e }),
                        );
                        self.postpone(video);
                        return Ok(None);
                    }
                    Err(e) => {
                        self.error("jellyfin");
                        self.postpone(video);
                        return Err(e);
                    }
                },
                None => None,
            };
            let id: Option<ProviderId> = series.as_ref().and_then(Item::provider_id);
            let episode = item.parent_index_number.zip(item.index_number);
            id.zip(episode).map(|(id, episode)| Title {
                id,
                episode: Some(episode),
            })
        } else {
            item.provider_id().map(|id| Title { id, episode: None })
        };
        Ok(Some(Query {
            title,
            hash,
            file_name: work
                .path
                .file_stem()
                .map_or_else(String::new, |n| n.to_string_lossy().into_owned()),
        }))
    }

    /// Descarga un candidato. `None` si queda guardado; si no, cómo acaba el turno.
    fn download(
        &mut self,
        n: usize,
        work: &Work,
        key: &str,
        video: &mut Video,
        candidate: &sources::Candidate,
        id: &Key,
    ) -> Result<Option<Turn>> {
        let name = self.sources[n].source.name();
        let content = loop {
            match self.sources[n].source.prepare() {
                Ok(allowed) => {
                    let quota = &mut self.memory(n).quota;
                    quota.allowed = allowed.or(quota.allowed);
                }
                Err(Unready::Rejected) => {
                    record(
                        Level::Warn,
                        "source_credentials_rejected",
                        &format!("{name} rechaza la contraseña; corregir sus credenciales"),
                        json!({ "source": name }),
                    );
                    self.error("source");
                    self.blocked = true;
                    let credentials = self.sources[n].source.credentials();
                    self.memory(n).rejected = credentials;
                    return Ok(Some(Turn::Down(None)));
                }
                Err(Unready::Down(down)) => {
                    record(
                        Level::Warn,
                        "source_login_failed",
                        &format!("no se puede iniciar sesión en {name}"),
                        json!({ "source": name }),
                    );
                    self.pause(n, down);
                    return Ok(Some(Turn::Down(None)));
                }
            }
            // La cuota se apunta antes de pedir: sin respuesta, cuenta como gastada. La
            // espera evita repetirlo si el proceso muere aquí.
            let before = self.memory(n).quota.remaining;
            self.memory(n).quota.remaining = before.map(|left| left.saturating_sub(1));
            self.ensure_reset(n);
            self.memory(n).quota.asked = self.settings.now();
            video.next = self.wait(video);
            self.checkpoint(key, video)?;

            let download = self.sources[n].source.download(candidate);
            if let Some(usage) = download.usage {
                let quota = &mut self.memory(n).quota;
                quota.remaining = usage.remaining.or(quota.remaining);
                quota.reset = usage.reset.unwrap_or(quota.reset);
                let total = usage.remaining.zip(usage.used);
                let total = total.map(|(a, b)| a.saturating_add(b));
                quota.allowed = quota.allowed.or(total);
                self.ensure_reset(n);
            }
            // Lo caducado que se repite no es todavía un fallo.
            let repeated =
                matches!(download.content, Err(Refusal::Expired)) && !self.sources[n].relogged;
            if !repeated {
                let result = if download.content.is_ok() {
                    "ok"
                } else {
                    "error"
                };
                self.count(n, "downloads_total", result);
            }
            match download.content {
                Ok(content) => break Some(content),
                Err(Refusal::Unusable) => {
                    self.error("source");
                    break None;
                }
                // Caducó la sesión y la petición no gastó cuota: se repite una vez.
                Err(Refusal::Expired) if !self.sources[n].relogged => {
                    self.sources[n].relogged = true;
                    self.memory(n).quota.remaining = before;
                    video.next = 0.0;
                }
                // Sigue caducada tras volver a entrar.
                Err(Refusal::Expired) => {
                    let down = Down { retry_after: None };
                    return Ok(Some(self.passing_failure(n, video, id, down)));
                }
                Err(Refusal::Passing(down)) => {
                    return Ok(Some(self.passing_failure(n, video, id, down)));
                }
                Err(Refusal::Failed) => {
                    self.file_failure(n, video, id);
                    return Ok(Some(Turn::Retry(video.next)));
                }
                Err(Refusal::Exhausted { reset }) => {
                    let reset = reset.unwrap_or(self.settings.now() + DAY);
                    let quota = &mut self.memory(n).quota;
                    quota.remaining = Some(0);
                    quota.reset = reset;
                    video.next = 0.0;
                    record(
                        Level::Warn,
                        "source_quota_exhausted",
                        &format!("cuota de descargas de {name} agotada"),
                        json!({ "source": name }),
                    );
                    return Ok(Some(Turn::NoQuota));
                }
            }
        };

        let mut entry = state::Candidate {
            status: Status::Invalid,
            score: 0.0,
            hearing_impaired: candidate.hearing_impaired,
            file: video.next_file(),
            digest: 0,
        };
        if let Some(content) = content {
            record(
                Level::Info,
                "subtitle_downloaded",
                &format!("descargado un subtítulo de «{}»", work.name()),
                json!({ "source": name, "video": work.name() }),
            );
            entry.digest = digest(&content);
            let known = video
                .candidates
                .values()
                .any(|c| c.digest == entry.digest && c.status != Status::Duplicate);
            if known {
                entry.status = Status::Duplicate;
            } else {
                write_atomic(&video.file(&self.subtitles, entry.file, true), &content)
                    .inspect_err(|_| self.error("file"))?;
                entry.status = Status::Raw;
            }
            self.sources[n].failures_in_a_row = 0;
        }
        video.failures.remove(id);
        video.candidates.insert(id.clone(), entry);
        video.progress.entry(name.to_owned()).or_default().downloads += 1;
        video.next = 0.0;
        self.checkpoint(key, video)?;
        Ok(None)
    }

    /// Lo que se sabe de la cuota caduca: sin hora de reinicio, en un día.
    fn ensure_reset(&mut self, n: usize) {
        let now = self.settings.now();
        let quota = &mut self.memory(n).quota;
        if quota.reset <= now {
            quota.reset = now + DAY;
        }
    }

    /// Apunta una descarga que falla sin decir nada del archivo: pausa la fuente. La cuota ya
    /// está descontada.
    fn passing_failure(&mut self, n: usize, video: &mut Video, id: &Key, down: Down) -> Turn {
        let now = self.settings.now();
        video.failures.entry(id.clone()).or_default().passed(now);
        video.failed_at = now;
        self.pause(n, down);
        if self.sources[n].source.limits().daily.is_none() {
            // Gastó cuota del servidor: no se repite hasta mañana o hasta que tocara.
            video.next = video.next.min(self.settings.now() + DAY);
            Turn::Down(Some(video.next))
        } else {
            // No cuesta cuota: al acabar la pausa.
            video.next = 0.0;
            Turn::Down(None)
        }
    }

    /// Apunta una descarga sin éxito que puede ser cosa del archivo. Si fallan varios
    /// seguidos se toma por avería del servicio.
    fn file_failure(&mut self, n: usize, video: &mut Video, id: &Key) {
        video.failures.entry(id.clone()).or_default().failed();
        video.failed_at = self.settings.now();
        video.rounds = video.rounds.saturating_add(1);
        self.sources[n].failures_in_a_row += 1;
        if self.sources[n].failures_in_a_row >= MAX_FAILURES_IN_A_ROW {
            // La pausa ya lo cuenta.
            self.pause(n, Down { retry_after: None });
        } else {
            self.error("source");
        }
    }

    /// Alinea un candidato descargado. `true` si no hay que seguir con el vídeo: era fiable
    /// o ha fallado el alineador.
    fn align(&mut self, work: &Work, key: &str, video: &mut Video, id: &Key) -> Result<bool> {
        let Some(number) = video.candidates.get(id).map(|c| c.file) else {
            return Ok(false);
        };
        let source = video.file(&self.subtitles, number, true);
        let target = video.file(&self.subtitles, number, false);
        let partial = target.with_extension("parcial");
        let began = Instant::now();
        let (mut outcome, mut errors) = if source.is_file() {
            aligner::align(self.settings, &self.ffmpeg, &work.path, &source, &partial)
        } else {
            (Outcome::Invalid, String::new())
        };
        let duration = began.elapsed();
        self.state
            .metrics
            .add("align_seconds_total", &[], duration.as_secs_f64());
        // Un subtítulo puede crecer al pasarlo a UTF-8; demasiado grande, no se podrá subir.
        let too_large = fs::metadata(&partial).is_ok_and(|m| m.len() > UPLOAD_LIMIT);
        if too_large && matches!(outcome, Outcome::Aligned(_)) {
            errors = "el alineado es demasiado grande".to_owned();
            outcome = Outcome::Invalid;
        }
        let (status, score) = match outcome {
            Outcome::Aligned(verdict) => {
                let content = read_limited(&partial, UPLOAD_LIMIT)
                    .map_err(|e| format!("no se puede leer lo alineado: {e}"))
                    .inspect_err(|_| self.error("file"))?;
                write_atomic(&target, &content).inspect_err(|_| self.error("file"))?;
                let status = if verdict.confident {
                    Status::Good
                } else {
                    Status::Fuzzy
                };
                (status, verdict.score)
            }
            Outcome::Invalid => (Status::Invalid, 0.0),
            Outcome::Failed => {
                self.error("aligner");
                record(
                    Level::Error,
                    "aligner_failed",
                    &format!("el alineador falla con «{}»", work.name()),
                    json!({
                        "video": work.name(),
                        "candidate": format!("{}:{}", id.source(), id.id()),
                        "duration_ms": duration.as_millis() as u64,
                        "error": errors,
                    }),
                );
                let _ = fs::remove_file(&partial);
                self.postpone(video);
                return Ok(true);
            }
        };
        let _ = fs::remove_file(&partial);
        let synchronized = status == Status::Good;
        let result = match status {
            Status::Good => "synchronized",
            Status::Invalid => "invalid",
            _ => "unsynchronized",
        };
        self.count_for(id, "candidates_total", result);
        let mut fields = json!({
            "video": work.name(),
            "candidate": format!("{}:{}", id.source(), id.id()),
            "synchronized": synchronized,
            "score": score,
            "duration_ms": duration.as_millis() as u64,
        });
        if !errors.is_empty() {
            fields["error"] = errors.into();
        }
        record(
            Level::Info,
            "subtitle_aligned",
            &format!("alineado un subtítulo de «{}»", work.name()),
            fields,
        );
        if let Some(candidate) = video.candidates.get_mut(id) {
            candidate.status = status;
            candidate.score = score;
        }
        if status == Status::Good {
            video.pending = Some(Choice {
                candidate: id.clone(),
                marked: false,
            });
            video.progress.clear();
            video.round_end = 0.0;
            video.next = 0.0;
        }
        self.checkpoint(key, video)?;
        let _ = fs::remove_file(source);
        Ok(status == Status::Good)
    }

    /// Sin nada fiable, deja elegido el mejor de lo descargado para marcarlo.
    fn choose_marked(&mut self, work: &Work, video: &mut Video) {
        let marked = video.uploaded.is_some() || work.item.streams().iter().any(Stream::is_marked);
        let best = video
            .candidates
            .iter()
            .filter(|c| c.1.status == Status::Fuzzy)
            .max_by(|a, b| a.1.score.total_cmp(&b.1.score))
            .map(|c| c.0.clone());
        // Solo se sube un marcado por vídeo: no se acumulan.
        if !marked {
            video.pending = best.map(|candidate| Choice {
                candidate,
                marked: true,
            });
        }
        let uploaded = video.uploaded.as_ref().map(|u| &u.choice);
        let keep = video.pending.as_ref().or(uploaded).map(|c| &c.candidate);
        for (id, candidate) in &video.candidates {
            if candidate.status == Status::Fuzzy && keep != Some(id) {
                let _ = fs::remove_file(video.file(&self.subtitles, candidate.file, false));
            }
        }
    }

    /// Sube lo elegido y lo da por hecho solo al verlo en Jellyfin.
    fn upload(&mut self, work: &Work, video: &mut Video) -> Result<()> {
        let Some(choice) = video.pending.clone() else {
            return Ok(());
        };
        let candidate = video.candidates.get(&choice.candidate);
        let hearing_impaired = candidate.is_some_and(|c| c.hearing_impaired);
        let content = candidate.and_then(|c| {
            let file = video.file(&self.subtitles, c.file, false);
            read_limited(&file, UPLOAD_LIMIT).ok()
        });
        let Some(content) = content else {
            self.error("file");
            record(
                Level::Error,
                "subtitle_missing",
                &format!("falta el subtítulo guardado de «{}»", work.name()),
                json!({ "video": work.name() }),
            );
            // Sin el candidato se podrá volver a descargar.
            video.pending = None;
            video.candidates.remove(&choice.candidate);
            video.progress.clear();
            video.round_end = 0.0;
            video.next = 0.0;
            return Ok(());
        };
        let language = if choice.marked {
            format!("spa.{MARK}")
        } else {
            "spa".to_owned()
        };
        let body = json!({
            "Language": language,
            "Format": "srt",
            "IsForced": false,
            "IsHearingImpaired": hearing_impaired,
            "Data": BASE64_STANDARD.encode(content),
        });
        let path = format!("/Videos/{}/Subtitles", work.item.id);
        if let Err(e) = self.jellyfin.request(Method::Post, &path, Some(&body)) {
            self.upload_failed(
                work,
                &choice,
                &format!("no se puede subir a «{}»", work.name()),
                &e,
            );
            self.delay_upload(video);
            return Ok(());
        }
        // Jellyfin vuelve a examinar el vídeo en segundo plano.
        for wait in [0, 2, 5] {
            self.settings.sleep(Duration::from_secs(wait));
            let item = match self.jellyfin.item(&work.item.id, "MediaStreams") {
                Ok(Ok(item)) => item,
                Ok(Err(e)) => {
                    self.upload_failed(
                        work,
                        &choice,
                        &format!("no se puede comprobar «{}»", work.name()),
                        &e,
                    );
                    self.delay_upload(video);
                    return Ok(());
                }
                Err(e) => {
                    self.error("jellyfin");
                    self.delay_upload(video);
                    return Err(e);
                }
            };
            let seen = item.is_some_and(|item| {
                item.streams().iter().any(|s| {
                    if choice.marked {
                        s.is_marked()
                    } else {
                        s.is_complete()
                    }
                })
            });
            if seen {
                video.pending = None;
                video.unseen = 0;
                video.upload_after = 0.0;
                video.upload_failures = 0;
                let (mark, result) = if choice.marked {
                    (" (posible desfase)", "marked")
                } else {
                    ("", "synchronized")
                };
                self.count_for(&choice.candidate, "uploads_total", result);
                record(
                    Level::Info,
                    "subtitle_uploaded",
                    &format!("subtítulo añadido a «{}»{mark}", work.name()),
                    json!({
                        "source": choice.candidate.source(),
                        "video": work.name(),
                        "marked": choice.marked,
                    }),
                );
                video.uploaded = Some(Uploaded {
                    item: work.item.id.clone(),
                    choice,
                });
                return Ok(());
            }
        }
        self.upload_failed(
            work,
            &choice,
            &format!("lo subido a «{}» aún no aparece", work.name()),
            "",
        );
        video.unseen += 1;
        self.delay_upload(video);
        if video.unseen >= MAX_UNSEEN_UPLOADS {
            record(
                Level::Warn,
                "upload_abandoned",
                &format!("se deja de subir a «{}»", work.name()),
                json!({ "video": work.name() }),
            );
            video.pending = None;
            video.dismissed = true;
        }
        Ok(())
    }

    fn upload_failed(&mut self, work: &Work, choice: &Choice, message: &str, error: &str) {
        self.count_for(&choice.candidate, "uploads_total", "error");
        self.error("jellyfin");
        let mut fields = json!({
            "source": choice.candidate.source(),
            "video": work.name(),
        });
        if !error.is_empty() {
            fields["error"] = error.into();
        }
        record(Level::Error, "upload_failed", message, fields);
    }
}

/// FNV-1a del contenido sin lo que no lo cambia: la marca de orden de bytes, los retornos de
/// carro y el espacio final.
fn digest(content: &[u8]) -> u64 {
    let content = content.strip_prefix(b"\xef\xbb\xbf").unwrap_or(content);
    content
        .trim_ascii_end()
        .iter()
        .filter(|&&b| b != b'\r')
        .fold(0xcbf2_9ce4_8422_2325, |hash, &b| {
            (hash ^ u64::from(b)).wrapping_mul(0x0100_0000_01b3)
        })
}
