//! Borra los subtítulos marcados que ya sobran. Tiene la clave de administrador, así que solo
//! habla con el Jellyfin de este equipo y no lee nada de `run`.

use std::ffi::OsString;
use std::time::{Duration, Instant};

use serde_json::{json, Value};

use super::aligner::limit_process;
use super::files::read_limited;
use super::hooks::Settings;
use super::http::{Http, Method};
use super::jellyfin::{local_url, Item, Jellyfin, Stream};
use super::journal::{record, Level};
use super::metrics::{Output, Values};
use super::{Options, Result};

const LIMIT: Duration = Duration::from_secs(3600);

/// El índice del marcado que se puede borrar: solo si el vídeo tiene otro externo en español
/// completo y sin marca.
fn surplus(item: &Item) -> Option<u32> {
    let streams = item.streams();
    if !streams.iter().any(|s| s.is_external && s.is_complete()) {
        return None;
    }
    streams
        .iter()
        .filter(|s| s.is_marked())
        .map(|s| s.index)
        .max()
}

fn marked(item: &Item) -> usize {
    item.streams()
        .iter()
        .filter(|s| Stream::is_marked(s))
        .count()
}

/// Lo hecho en una limpieza.
#[derive(Default)]
struct Tally {
    removed: u32,
    errors: u32,
}

fn values(tally: &Tally, success: Option<f64>) -> Values {
    let mut values = Values::default();
    values.set("clean_last_removed", &[], f64::from(tally.removed));
    values.set("clean_last_errors", &[], f64::from(tally.errors));
    if let Some(success) = success {
        values.set("clean_last_success_timestamp_seconds", &[], success);
    }
    values
}

pub fn command(arguments: Vec<OsString>) -> Result<bool> {
    let options = Options::parse(
        arguments,
        &["--jellyfin-url", "--admin-key-file", "--metrics-file"],
    )?;
    let settings = Settings::load();
    let began = Instant::now();
    let mut output = Output::new(options.path("--metrics-file").ok());
    // `clean` no tiene estado: la última vez que fue bien está en lo que escribió.
    let success = output.previous("clean_last_success_timestamp_seconds");
    let died = Tally {
        removed: 0,
        errors: 1,
    };
    output.prepare_abort(values(&died, success), "clean_last_pass_timestamp_seconds");
    record(
        Level::Info,
        "pass_started",
        "empieza la limpieza",
        Value::Null,
    );

    let mut tally = Tally::default();
    let result = remove(&options, &settings, &mut tally);
    if result.is_err() {
        tally.errors += 1;
    }
    output.disarm();
    let now = settings.now();
    let success = if matches!(result, Ok(true)) {
        Some(now)
    } else {
        success
    };
    let mut values = values(&tally, success);
    values.set("clean_last_pass_timestamp_seconds", &[], now);
    output.write(&values);
    record(
        Level::Info,
        "pass_finished",
        "limpieza terminada",
        json!({
            "duration_ms": began.elapsed().as_millis() as u64,
            "removed": tally.removed,
            "errors": tally.errors,
        }),
    );
    result
}

fn remove(options: &Options, settings: &Settings, tally: &mut Tally) -> Result<bool> {
    let url = local_url(&options.text("--jellyfin-url")?)?;
    let file = options.path("--admin-key-file")?;
    let key = read_limited(&file, 4096)
        .map_err(|e| format!("no se puede leer {}: {e}", file.display()))?;
    let key = String::from_utf8(key)
        .ok()
        .map(|k| k.trim().to_owned())
        .filter(|k| !k.is_empty() && k.bytes().all(|b| b.is_ascii_alphanumeric()))
        .ok_or_else(|| format!("{} no tiene una clave", file.display()))?;

    limit_process(settings, settings.pass_limit.min(LIMIT));
    let http = Http::new(settings);
    let mut jellyfin = Jellyfin::new(&http, url, "jellyfin-subtitles-clean");
    jellyfin.set_token(key);
    let mut success = true;
    for item in jellyfin.videos("MediaStreams")? {
        if surplus(&item).is_none() {
            continue;
        }
        // Jellyfin numera primero los externos: cada borrado (o una subida de `run` mientras
        // tanto) desplaza los índices. Se vuelven a leer justo antes de cada uno.
        let mut before = usize::MAX;
        // Lo que falle en un vídeo no detiene a los demás.
        let failure = loop {
            let fresh = match jellyfin.item(&item.id, "MediaStreams")? {
                Ok(Some(fresh)) => fresh,
                Ok(None) => break None,
                Err(e) => break Some(e),
            };
            let Some(index) = surplus(&fresh) else {
                break None;
            };
            if marked(&fresh) >= before {
                break Some("Jellyfin no refleja el borrado".to_owned());
            }
            before = marked(&fresh);
            let path = format!("/Videos/{}/Subtitles/{index}", item.id);
            if let Err(e) = jellyfin.alone(Method::Delete, &path)? {
                break Some(e);
            }
            tally.removed += 1;
            record(
                Level::Info,
                "subtitle_removed",
                "borrado un subtítulo marcado que ya sobraba",
                json!({ "video": fresh.label() }),
            );
        };
        if let Some(e) = failure {
            tally.errors += 1;
            record(
                Level::Error,
                "jellyfin_error",
                "no se puede limpiar un vídeo; se deja para otra vez",
                json!({ "video": item.label(), "error": e }),
            );
            success = false;
        }
    }
    Ok(success)
}
