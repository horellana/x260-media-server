//! El registro de `run` y `clean`: un objeto JSON por línea en la salida de errores, que acaba
//! en Loki. `register` no lo inicia y escribe texto (ver `log`).
//!
//! Campos fijos: `time`, `level`, `event` (estable: lo usan los paneles), `message`, `command`,
//! `pass` (la invocación) y `seq`, que además impide que Loki descarte líneas iguales.

use std::hash::{BuildHasher, Hasher, RandomState};
use std::io::Write;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::OnceLock;

use serde_json::{Map, Value};

use super::hooks::Settings;
use super::metrics;

/// Lo más que ocupa el campo `error`, que suele venir de otro programa.
const ERROR_LIMIT: usize = 500;

#[derive(Clone, Copy)]
pub enum Level {
    Info,
    Warn,
    Error,
}

struct Journal {
    command: &'static str,
    pass: String,
    /// Solo por la hora, que en las pruebas es otra.
    settings: Settings,
    seq: AtomicU64,
}

static JOURNAL: OnceLock<Journal> = OnceLock::new();

/// Desde aquí todo lo que se escribe es JSON, también un pánico.
pub fn start(command: &'static str) {
    let _ = JOURNAL.set(Journal {
        command,
        pass: format!("{:016x}", RandomState::new().build_hasher().finish()),
        settings: Settings::load(),
        seq: AtomicU64::new(0),
    });
    std::panic::set_hook(Box::new(|info| {
        // Sin el mensaje del pánico, que puede citar datos de fuera: solo dónde ha sido.
        let place = info
            .location()
            .map_or_else(String::new, |at| format!(" en {}:{}", at.file(), at.line()));
        record(
            Level::Error,
            "panic",
            &format!("fallo interno{place}"),
            Value::Null,
        );
        if let Some(journal) = JOURNAL.get() {
            metrics::abort(journal.settings.now());
        }
    }));
}

/// Escribe un suceso. `fields` es un objeto con sus datos, o `Value::Null`.
pub fn record(level: Level, event: &str, message: &str, fields: Value) {
    let Some(journal) = JOURNAL.get() else {
        super::log(message);
        return;
    };
    let mut record = match fields {
        Value::Object(fields) => fields,
        _ => Map::new(),
    };
    if let Some(Value::String(error)) = record.get_mut("error") {
        *error = error.chars().take(ERROR_LIMIT).collect();
    }
    let level = match level {
        Level::Info => "info",
        Level::Warn => "warn",
        Level::Error => "error",
    };
    let seq = journal.seq.fetch_add(1, Ordering::Relaxed) + 1;
    for (name, value) in [
        ("time", Value::from(rfc3339(journal.settings.now()))),
        ("level", level.into()),
        ("event", event.into()),
        ("message", message.into()),
        ("command", journal.command.into()),
        ("pass", journal.pass.as_str().into()),
        ("seq", seq.into()),
    ] {
        record.insert(name.to_owned(), value);
    }
    let mut line = Value::Object(record).to_string();
    line.push('\n');
    // De una vez y sin `eprintln!`, que con la salida cerrada provocaría un pánico.
    let _ = std::io::stderr().write_all(line.as_bytes());
}

/// Segundos Unix como `2027-01-01T12:00:00.000Z`.
pub fn rfc3339(time: f64) -> String {
    let millis = (time * 1000.0).round() as i64;
    let (seconds, millis) = (millis.div_euclid(1000), millis.rem_euclid(1000));
    let (days, second) = (seconds.div_euclid(86400), seconds.rem_euclid(86400));
    // La inversa de la cuenta de `parse_time`: años contados desde marzo, en ciclos de 400.
    let days = days + 719_468;
    let (era, of_era) = (days.div_euclid(146_097), days.rem_euclid(146_097));
    let year = (of_era - of_era / 1460 + of_era / 36524 - of_era / 146_096) / 365;
    let of_year = of_era - (365 * year + year / 4 - year / 100);
    let month = (5 * of_year + 2) / 153;
    let day = of_year - (153 * month + 2) / 5 + 1;
    let month = if month < 10 { month + 3 } else { month - 9 };
    let year = year + era * 400 + i64::from(month <= 2);
    format!(
        "{year:04}-{month:02}-{day:02}T{:02}:{:02}:{:02}.{millis:03}Z",
        second / 3600,
        second / 60 % 60,
        second % 60
    )
}
