//! Descarga de subtítulos: las subórdenes `run`, `register` y `clean`.

mod aligner;
mod clean;
mod files;
mod hooks;
mod http;
mod jellyfin;
mod journal;
mod metrics;
mod register;
mod run;
mod sources;
mod state;

use std::ffi::OsString;
use std::io::Write;
use std::path::PathBuf;
use std::process::ExitCode;

use serde_json::Value;

const USER_AGENT: &str = concat!("x260-jellyfin-subtitles v", env!("CARGO_PKG_VERSION"));

/// Un error que termina la orden. El texto se escribe en el registro: nunca lleva secretos,
/// cuerpos de respuestas ni direcciones recibidas de fuera.
type Result<T> = std::result::Result<T, String>;

/// Escribe un aviso de `register`, en texto (`run` y `clean` usan `journal`). Los nombres vienen de fuera: sin caracteres de control no pueden
/// falsificar líneas del registro.
fn log(message: &str) {
    let clean: String = message
        .chars()
        .map(|c| if c.is_control() { ' ' } else { c })
        .collect();
    // Sin `eprintln!`: con la salida cerrada provocaría un pánico.
    let _ = writeln!(std::io::stderr(), "jellyfin-subtitles: {clean}");
}

/// Segundos Unix de una fecha como `2027-01-02T00:00:00.0000000Z`, en UTC. `None` si no lo es.
fn parse_time(text: &str) -> Option<f64> {
    let field = |from: usize, to: usize, low: i64, high: i64| {
        let n: i64 = text.get(from..to)?.parse().ok()?;
        (low..=high).contains(&n).then_some(n)
    };
    let separators = [(4, b'-'), (7, b'-'), (10, b'T'), (13, b':'), (16, b':')];
    if separators
        .iter()
        .any(|&(i, c)| text.as_bytes().get(i) != Some(&c))
    {
        return None;
    }
    let (year, month, day) = (
        field(0, 4, 1, 9999)?,
        field(5, 7, 1, 12)?,
        field(8, 10, 1, 31)?,
    );
    let (hour, minute, second) = (
        field(11, 13, 0, 23)?,
        field(14, 16, 0, 59)?,
        field(17, 19, 0, 60)?,
    );
    // Días desde 1970 con los años contados desde marzo, así febrero queda al final.
    let year = if month <= 2 { year - 1 } else { year };
    let of_year = (153 * ((month + 9) % 12) + 2) / 5 + day - 1;
    let days = year * 365 + year / 4 - year / 100 + year / 400 + of_year - 719_468;
    Some((days * 86400 + hour * 3600 + minute * 60 + second) as f64)
}

/// Opciones `--nombre valor` de la línea de órdenes.
struct Options(Vec<(String, OsString)>);

impl Options {
    fn parse(arguments: Vec<OsString>, allowed: &[&str]) -> Result<Self> {
        let mut options = Vec::new();
        let mut arguments = arguments.into_iter();
        while let Some(name) = arguments.next() {
            let name = name.to_string_lossy().into_owned();
            if !allowed.contains(&name.as_str()) {
                return Err(format!("opción desconocida: {name}"));
            }
            let value = arguments
                .next()
                .ok_or_else(|| format!("falta el valor de {name}"))?;
            options.push((name, value));
        }
        Ok(Self(options))
    }

    fn all<'a>(&'a self, name: &'a str) -> impl Iterator<Item = &'a OsString> {
        self.0.iter().filter(move |o| o.0 == name).map(|o| &o.1)
    }

    fn path(&self, name: &str) -> Result<PathBuf> {
        self.all(name)
            .next()
            .map(PathBuf::from)
            .ok_or_else(|| format!("falta la opción {name}"))
    }

    fn text(&self, name: &str) -> Result<String> {
        self.path(name)?
            .into_os_string()
            .into_string()
            .map_err(|_| format!("el valor de {name} no es texto"))
    }
}

pub fn command(name: &str, arguments: Vec<OsString>) -> ExitCode {
    match name {
        "run" => journal::start("run"),
        "clean" => journal::start("clean"),
        _ => {}
    }
    let result = match name {
        "run" => run::command(arguments),
        "register" => register::command(arguments),
        _ => clean::command(arguments),
    };
    match result {
        Ok(true) => ExitCode::SUCCESS,
        Ok(false) => ExitCode::FAILURE,
        Err(message) => {
            journal::record(journal::Level::Error, "fatal_error", &message, Value::Null);
            ExitCode::FAILURE
        }
    }
}
