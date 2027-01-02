//! Lo que `run` recuerda entre pasadas, en DIR/state.json. No guarda secretos.
//!
//! Compatibilidad: un campo nuevo lleva `serde(default)` y no cambia `VERSION`, así se lee lo
//! ya escrito; cualquier otro cambio de formato la sube. Un estado ilegible o de otra versión
//! se aparta, sin borrarlo, y se empieza de cero.

use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::io;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};
use serde_json::Value;

use super::files::{read_limited, write_atomic};
use super::metrics::Values;
use super::Result;

const VERSION: u64 = 1;
const LIMIT: u64 = 64 * 1024 * 1024;
const DAY: f64 = 86400.0;
/// Un vídeo que Jellyfin deja de listar se olvida pasados 30 días. Es 31 porque la última vez
/// que se vio se apunta como mucho una vez al día.
const FORGET_AFTER: f64 = 31.0 * DAY;

#[derive(Default, Serialize, Deserialize)]
pub struct State {
    version: u64,
    /// Por el nombre estable de cada fuente. Las que este binario no conoce se conservan.
    #[serde(default)]
    pub sources: BTreeMap<String, SourceState>,
    serial: u64,
    /// Por ruta, que identifica al archivo: Jellyfin saca de ella el identificador, así que
    /// vuelve con el mismo tras faltar, pero sin lo subido.
    videos: BTreeMap<String, Video>,
    /// Lo que Jellyfin ha listado, por la ruta que da. `None` hasta la primera lista.
    #[serde(default)]
    seen: Option<BTreeMap<String, Seen>>,
    /// Las métricas: los contadores siguen de una pasada a otra.
    #[serde(default)]
    pub metrics: Values,
    /// Lo que hay en el disco, para no reescribirlo sin cambios.
    #[serde(skip)]
    written: Vec<u8>,
}

#[derive(Serialize, Deserialize)]
struct Seen {
    /// Cuándo apareció. Falta en lo que ya estaba la primera vez.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    first: Option<f64>,
    /// La última vez que se listó, con un día de margen para no escribir en cada pasada.
    listed: f64,
}

#[derive(Default, Serialize, Deserialize)]
#[serde(default)]
pub struct SourceState {
    pub quota: Quota,
    /// Archivo de credenciales con el que se rechazó la contraseña.
    pub rejected: Option<Fingerprint>,
    /// Falla: no se le pregunta antes de esta hora.
    pub paused_until: f64,
}

/// Descargas que quedan, según el servidor o el tope propio, descontando cada petición antes
/// de hacerla.
#[derive(Default, Serialize, Deserialize)]
pub struct Quota {
    pub remaining: Option<u32>,
    pub reset: f64,
    /// Cuándo se pidió la última descarga: un reloj anterior a eso ha saltado hacia atrás.
    #[serde(default)]
    pub asked: f64,
    /// Total diario de la cuenta.
    #[serde(default)]
    pub allowed: Option<u32>,
}

#[derive(PartialEq, Serialize, Deserialize)]
pub struct Fingerprint {
    pub modified: (i64, i64),
    pub size: u64,
}

#[derive(Clone, Default, PartialEq, Serialize, Deserialize)]
pub struct Video {
    serial: u64,
    /// Tamaño del vídeo: si cambia, es otro archivo y se olvida lo anterior.
    pub size: u64,
    /// No se vuelve a buscar antes de esta hora.
    pub next: f64,
    /// Intentos completados sin nada fiable: alargan la espera.
    pub rounds: u32,
    /// Por fuente, lo hecho en la búsqueda en curso.
    #[serde(default)]
    pub progress: BTreeMap<String, Progress>,
    /// La búsqueda se dio por acabada con alguna fuente pendiente: hasta esta hora no se
    /// vuelve a preguntar a las que terminaron. 0 si no.
    #[serde(default)]
    pub round_end: f64,
    /// Fuentes cuya búsqueda de este vídeo falló la última vez: va detrás de los demás.
    #[serde(default)]
    pub search_failed: BTreeSet<String>,
    /// Último fallo al buscar o descargar: entre los que fallan, va antes el que más lleva
    /// esperando.
    #[serde(default)]
    pub failed_at: f64,
    pub candidates: BTreeMap<Key, Candidate>,
    /// Descargas fallidas de candidatos que aún no se tienen.
    #[serde(default)]
    pub failures: BTreeMap<Key, Failures>,
    /// Elegido y aún sin ver en Jellyfin.
    pub pending: Option<Choice>,
    /// Subidas que Jellyfin aceptó y no han aparecido.
    pub unseen: u32,
    /// Tras una subida que falla o no aparece, no se repite antes de esta hora.
    #[serde(default)]
    pub upload_after: f64,
    /// Subidas seguidas sin éxito: alargan esa espera.
    #[serde(default)]
    pub upload_failures: u32,
    /// Ha faltado de alguna lista desde la última vez que se miró: si lo subido ya no está,
    /// no lo ha borrado nadie.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub away: bool,
    /// Visto en Jellyfin.
    pub uploaded: Option<Uploaded>,
    /// Alguien borró lo subido, o nunca llega a aparecer: no se repone.
    pub dismissed: bool,
    /// Ya se registró que ninguna fuente tiene nada: no se repite en cada búsqueda.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub without_candidates: bool,
}

impl Video {
    /// Ya se ha buscado algo para él.
    pub fn searched(&self) -> bool {
        self.next > 0.0
            || self.rounds > 0
            || self.dismissed
            || self.pending.is_some()
            || !self.candidates.is_empty()
    }

    /// Algo de una fuente en uso falló la última vez, al buscar o al descargar un candidato
    /// que aún se pide: va detrás de los demás, para no cortarles el paso.
    pub fn held_back(&self, used: impl Fn(&str) -> bool) -> bool {
        self.search_failed.iter().any(|source| used(source))
            || self
                .failures
                .iter()
                .any(|(key, failures)| !failures.discarded() && used(&key.source))
    }
}

#[derive(Clone, Default, PartialEq, Serialize, Deserialize)]
pub struct Progress {
    pub downloads: u32,
    /// Consultada y sin nada más que pedirle.
    pub done: bool,
}

/// Un candidato: la fuente y su identificador en ella. Se guarda como "fuente:id".
#[derive(Clone, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(into = "String", from = "String")]
pub struct Key {
    source: String,
    id: String,
}

impl Key {
    pub fn new(source: &str, id: &str) -> Self {
        Self {
            source: source.to_owned(),
            id: id.to_owned(),
        }
    }
}

impl Key {
    pub fn source(&self) -> &str {
        &self.source
    }

    pub fn id(&self) -> &str {
        &self.id
    }
}

impl From<Key> for String {
    fn from(key: Key) -> Self {
        format!("{}:{}", key.source, key.id)
    }
}

impl From<String> for Key {
    fn from(text: String) -> Self {
        let (source, id) = text.split_once(':').unwrap_or(("", &text));
        Self::new(source, id)
    }
}

#[derive(Clone, Copy, Default, PartialEq, Serialize, Deserialize)]
pub struct Failures {
    /// Todas: retrasan al candidato detrás de los que han fallado menos.
    pub total: u32,
    /// Las que no dicen nada del archivo.
    #[serde(default)]
    pub passing: u32,
    /// Cuándo fue la primera de esas.
    #[serde(default)]
    pub since: f64,
    /// Fueron demasiadas durante demasiado tiempo: no se pide más.
    #[serde(default)]
    pub gave_up: bool,
    /// Las achacables a ese archivo y no al servicio: al llegar al tope no se pide más.
    pub own: u32,
}

/// Veces que se pide un candidato que falla, antes de descartarlo.
const MAX_FAILURES: u32 = 3;
/// Si el fallo no dice nada del archivo, además ha de durar esto: una caída larga del
/// servicio no hace perder candidatos.
const GIVE_UP_AFTER: f64 = 3.0 * DAY;

impl Failures {
    /// Apunta una descarga fallida que no dice nada del archivo.
    pub fn passed(&mut self, now: f64) {
        // Sin fecha, o el reloj ha saltado hacia atrás: se cuenta desde ahora.
        if self.since == 0.0 || now < self.since {
            self.since = now;
        }
        self.total = self.total.saturating_add(1);
        self.passing = self.passing.saturating_add(1);
        // Se decide al fallar: pasado el plazo, aún se prueba una vez más.
        self.gave_up = self.passing >= MAX_FAILURES && now - self.since >= GIVE_UP_AFTER;
    }

    /// Apunta una achacable al archivo.
    pub fn failed(&mut self) {
        self.total = self.total.saturating_add(1);
        self.own = self.own.saturating_add(1);
    }

    pub fn discarded(&self) -> bool {
        self.gave_up || self.own >= MAX_FAILURES
    }
}

#[derive(Clone, PartialEq, Serialize, Deserialize)]
pub struct Candidate {
    pub status: Status,
    pub score: f64,
    pub hearing_impaired: bool,
    /// Número de sus archivos guardados: el identificador viene de fuera y no va en un nombre.
    pub file: u64,
    /// Resumen del contenido descargado, para no alinear dos veces lo mismo.
    pub digest: u64,
}

#[derive(Clone, Copy, PartialEq, Serialize, Deserialize)]
pub enum Status {
    /// Descargado y sin alinear.
    Raw,
    Invalid,
    /// Alineado sin garantías.
    Fuzzy,
    Good,
    /// Mismo contenido que otro ya descargado.
    Duplicate,
}

#[derive(Clone, PartialEq, Serialize, Deserialize)]
pub struct Choice {
    pub candidate: Key,
    pub marked: bool,
}

#[derive(Clone, PartialEq, Serialize, Deserialize)]
pub struct Uploaded {
    /// Identificador del vídeo en Jellyfin cuando se vio.
    pub item: String,
    pub choice: Choice,
}

impl Video {
    pub fn failures(&self, key: &Key) -> Failures {
        self.failures.get(key).copied().unwrap_or_default()
    }

    /// El número de archivo del siguiente candidato.
    pub fn next_file(&self) -> u64 {
        self.candidates.values().map(|c| c.file).max().unwrap_or(0) + 1
    }

    /// Borra lo guardado de un vídeo que ya no está o ha cambiado.
    pub fn remove_files(&self, directory: &Path) {
        for candidate in self.candidates.values() {
            for raw in [true, false] {
                let _ = fs::remove_file(self.file(directory, candidate.file, raw));
            }
        }
    }

    /// El subtítulo guardado, tal como se descargó o ya alineado.
    pub fn file(&self, directory: &Path, number: u64, raw: bool) -> PathBuf {
        let kind = if raw { "descarga" } else { "srt" };
        directory.join(format!("{}-{number}.{kind}", self.serial))
    }
}

pub enum Loaded {
    State(State),
    /// Se apartó uno que no se pudo leer.
    SetAside(State, PathBuf),
}

impl State {
    fn new() -> Self {
        Self {
            version: VERSION,
            ..Self::default()
        }
    }

    pub fn load(path: &Path, now: f64) -> Result<Loaded> {
        let data = match read_limited(path, LIMIT) {
            Ok(data) => data,
            Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(Loaded::State(Self::new())),
            Err(e) => return Err(format!("no se puede leer {}: {e}", path.display())),
        };
        let state: Option<Self> = serde_json::from_slice::<Value>(&data)
            .ok()
            .filter(|v| v["version"].as_u64() == Some(VERSION))
            .and_then(|v| serde_json::from_value(v).ok());
        if let Some(mut state) = state {
            state.written = data;
            return Ok(Loaded::State(state));
        }
        let aside = path.with_extension(format!("json.apartado-{}", (now * 1000.0) as u64));
        fs::rename(path, &aside).map_err(|e| format!("no se puede apartar el estado: {e}"))?;
        Ok(Loaded::SetAside(Self::new(), aside))
    }

    /// Escribe el estado solo si ha cambiado.
    pub fn save(&mut self, path: &Path) -> Result<()> {
        let data = serde_json::to_vec(self).map_err(|_| "no se puede generar el estado")?;
        if data != self.written {
            write_atomic(path, &data)?;
            self.written = data;
        }
        Ok(())
    }

    /// Lo recordado del vídeo de esa ruta.
    pub fn get(&self, path: &str) -> Option<&Video> {
        self.videos.get(path)
    }

    /// La entrada del vídeo, vacía si no la había o si el archivo ha cambiado.
    pub fn video(&mut self, path: &str, size: u64) -> Video {
        match self.videos.get(path) {
            Some(video) if video.size == size => video.clone(),
            _ => {
                self.serial += 1;
                Video {
                    serial: self.serial,
                    size,
                    ..Video::default()
                }
            }
        }
    }

    /// La entrada de esa ruta si era de otro archivo.
    pub fn replaced(&self, path: &str, size: u64) -> Option<&Video> {
        self.videos.get(path).filter(|v| v.size != size)
    }

    /// Apunta que faltan los subidos cuyo archivo no está en `present`.
    pub fn mark_away(&mut self, present: &BTreeSet<&str>) {
        for (path, video) in &mut self.videos {
            if video.uploaded.is_some() && !present.contains(path.as_str()) {
                video.away = true;
            }
        }
    }

    /// Guarda la entrada; `true` si cambia algo.
    pub fn put(&mut self, path: &str, video: &Video) -> bool {
        let changed = self.videos.get(path) != Some(video);
        if changed {
            self.videos.insert(path.to_owned(), video.clone());
        }
        changed
    }

    /// Apunta lo que Jellyfin lista (`listed`, sus rutas; `files`, las reales que existen) y
    /// devuelve las entradas olvidadas, para borrar sus archivos. Una lista vacía no dice
    /// nada.
    pub fn observe(
        &mut self,
        listed: &BTreeSet<&str>,
        files: &BTreeSet<&str>,
        now: f64,
    ) -> Vec<Video> {
        if listed.is_empty() {
            return Vec::new();
        }
        let first_time = self.seen.is_none();
        let seen = self.seen.get_or_insert_with(BTreeMap::new);
        let mut present = |path: &str, first: Option<f64>| {
            let entry = seen
                .entry(path.to_owned())
                .or_insert(Seen { first, listed: now });
            if now - entry.listed >= DAY {
                entry.listed = now;
            }
        };
        for &path in listed {
            present(path, (!first_time).then_some(now));
        }
        for &path in files {
            if self.videos.contains_key(path) {
                present(path, None);
            }
        }
        // Lo recordado de antes que ya no se lista también caduca.
        for path in self.videos.keys() {
            seen.entry(path.clone()).or_insert(Seen {
                first: None,
                listed: now,
            });
        }
        let mut forgotten = Vec::new();
        seen.retain(|path, entry| {
            let keep = now - entry.listed <= FORGET_AFTER;
            if !keep {
                forgotten.extend(self.videos.remove(path));
            }
            keep
        });
        forgotten
    }

    /// Cuándo apareció, si fue después de la primera lista.
    pub fn first_seen(&self, path: &str) -> Option<f64> {
        self.seen.as_ref()?.get(path)?.first
    }
}
