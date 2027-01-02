//! Métricas en el formato de texto de Prometheus, para node-exporter. Los valores de `run` se
//! guardan en su estado: los contadores siguen de una pasada a otra. Las etiquetas son
//! siempre de un conjunto pequeño y fijo, nunca títulos ni identificadores.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::sync::Mutex;

use serde::{Deserialize, Serialize};

use super::files::{read_limited, write_public};
use super::journal::{record, Level};

/// Cada métrica y su ayuda, sin el prefijo. Las que acaban en `_total` son contadores.
const METRICS: &[(&str, &str)] = &[
    ("videos", "Videos por estado de sus subtitulos en espanol."),
    ("library_videos", "Videos que mira el programa."),
    (
        "library_videos_with_spanish",
        "Videos con subtitulos en espanol completos.",
    ),
    ("searches_total", "Busquedas por fuente y resultado."),
    ("downloads_total", "Descargas por fuente y resultado."),
    (
        "candidates_total",
        "Candidatos alineados por fuente y resultado.",
    ),
    (
        "uploads_total",
        "Subidas a Jellyfin por fuente y resultado.",
    ),
    ("errors_total", "Errores por causa."),
    (
        "source_paused",
        "1 si la fuente esta en pausa por un fallo.",
    ),
    (
        "source_quota_remaining",
        "Descargas que quedan hoy en la fuente.",
    ),
    ("cpu_seconds_total", "Tiempo de procesador usado."),
    (
        "memory_peak_bytes",
        "Memoria residente maxima de la ultima pasada.",
    ),
    ("align_seconds_total", "Tiempo alineando."),
    ("pass_running", "1 mientras hay una pasada en marcha."),
    ("pass_duration_seconds", "Duracion de la ultima pasada."),
    ("passes_total", "Pasadas terminadas por resultado."),
    (
        "last_pass_timestamp_seconds",
        "Cuando termino la ultima pasada.",
    ),
    (
        "last_success_timestamp_seconds",
        "Cuando termino bien la ultima pasada.",
    ),
    (
        "clean_last_pass_timestamp_seconds",
        "Cuando termino la ultima limpieza.",
    ),
    (
        "clean_last_success_timestamp_seconds",
        "Cuando termino bien la ultima limpieza.",
    ),
    (
        "clean_last_removed",
        "Subtitulos borrados en la ultima limpieza.",
    ),
    ("clean_last_errors", "Errores de la ultima limpieza."),
];

#[derive(Clone, Default, PartialEq, Serialize, Deserialize)]
#[serde(transparent)]
pub struct Values(BTreeMap<String, f64>);

/// El nombre de una muestra: `nombre` o `nombre{etiqueta="valor",...}`.
fn sample(name: &str, labels: &[(&str, &str)]) -> String {
    if labels.is_empty() {
        return name.to_owned();
    }
    let labels: Vec<String> = labels
        .iter()
        .map(|(label, value)| format!("{label}=\"{value}\""))
        .collect();
    format!("{name}{{{}}}", labels.join(","))
}

/// A microsegundos: con más cifras, el estado no las relee exactas y un contador podría
/// retroceder.
fn rounded(value: f64) -> f64 {
    (value * 1e6).round() / 1e6
}

fn name_of(sample: &str) -> &str {
    sample.split('{').next().unwrap_or(sample)
}

impl Values {
    pub fn add(&mut self, name: &str, labels: &[(&str, &str)], value: f64) {
        let total = self.0.entry(sample(name, labels)).or_default();
        *total = rounded(*total + value);
    }

    pub fn set(&mut self, name: &str, labels: &[(&str, &str)], value: f64) {
        self.0.insert(sample(name, labels), rounded(value));
    }

    pub fn get(&self, name: &str, labels: &[(&str, &str)]) -> Option<f64> {
        self.0.get(&sample(name, labels)).copied()
    }

    /// Quita todas las muestras de una métrica.
    pub fn remove(&mut self, name: &str) {
        self.0.retain(|sample, _| name_of(sample) != name);
    }

    /// La suma de las muestras de `name` que no llevan `except`.
    pub fn sum(&self, name: &str, except: Option<&str>) -> f64 {
        self.0
            .iter()
            .filter(|(sample, _)| name_of(sample) == name)
            .filter(|(sample, _)| except.is_none_or(|e| !sample.contains(e)))
            .map(|(_, value)| value)
            .sum()
    }

    fn render(&self) -> String {
        let mut text = String::new();
        for (name, help) in METRICS {
            let samples: Vec<_> = self
                .0
                .iter()
                .filter(|(sample, _)| name_of(sample) == *name)
                .collect();
            if samples.is_empty() {
                continue;
            }
            let kind = if name.ends_with("_total") {
                "counter"
            } else {
                "gauge"
            };
            text += &format!("# HELP subtitles_{name} {help}\n# TYPE subtitles_{name} {kind}\n");
            for (sample, value) in samples {
                text += &format!("subtitles_{sample} {value}\n");
            }
        }
        text
    }
}

/// El archivo de métricas, si se ha pedido.
#[derive(Default)]
pub struct Output {
    path: Option<PathBuf>,
    /// Ya se avisó de que no se puede escribir: una vez por invocación.
    warned: bool,
}

impl Output {
    pub fn new(path: Option<PathBuf>) -> Self {
        Self {
            path,
            warned: false,
        }
    }

    /// No poder escribirlas no detiene la pasada.
    pub fn write(&mut self, values: &Values) {
        let Some(path) = &self.path else {
            return;
        };
        if let Err(e) = write_public(path, values.render().as_bytes()) {
            if !self.warned {
                self.warned = true;
                record(
                    Level::Warn,
                    "metrics_unavailable",
                    &format!("no se pueden escribir las métricas: {e}"),
                    serde_json::Value::Null,
                );
            }
        }
    }

    /// Deja preparado lo que se escribirá si el proceso muere a medias; `stamp` recibe la
    /// hora en que ocurra.
    pub fn prepare_abort(&self, values: Values, stamp: &'static str) {
        if let (Some(path), Ok(mut abort)) = (&self.path, ABORT.lock()) {
            *abort = Some((path.clone(), values, stamp));
        }
    }

    /// Ya no hace falta: se ha terminado.
    pub fn disarm(&self) {
        if let Ok(mut abort) = ABORT.lock() {
            *abort = None;
        }
    }

    /// Un valor de lo escrito la vez anterior. Un archivo ilegible o mal formado no dice
    /// nada.
    pub fn previous(&self, name: &str) -> Option<f64> {
        let data = read_limited(self.path.as_deref()?, 64 * 1024).ok()?;
        let prefix = format!("subtitles_{name} ");
        let text = String::from_utf8(data).ok()?;
        let value = text.lines().find_map(|l| l.strip_prefix(&prefix))?;
        value.parse().ok().filter(|v: &f64| v.is_finite())
    }
}

static ABORT: Mutex<Option<(PathBuf, Values, &'static str)>> = Mutex::new(None);

/// El proceso va a morir: escribe lo preparado. Sin esperar al cerrojo, que puede tener quien
/// ha fallado.
pub fn abort(now: f64) {
    if let Ok(mut abort) = ABORT.try_lock() {
        if let Some((path, mut values, stamp)) = abort.take() {
            values.set(stamp, &[], now);
            let _ = write_public(Path::new(&path), values.render().as_bytes());
        }
    }
}

/// Procesador (segundos) y memoria residente máxima (bytes) de un proceso, o de sus hijos ya
/// recogidos (en memoria, el mayor de ellos).
#[derive(Clone, Copy, Default)]
pub struct Usage {
    pub cpu: f64,
    pub memory: f64,
}

/// `[propio, hijos]`.
pub fn usage() -> [Usage; 2] {
    [libc::RUSAGE_SELF, libc::RUSAGE_CHILDREN].map(|who| {
        let mut usage = std::mem::MaybeUninit::<libc::rusage>::zeroed();
        // Única llamada sin envoltorio seguro: rustix no la tiene. La estructura empieza a
        // cero, que es un valor válido, y el núcleo solo escribe dentro de ella.
        let usage = unsafe {
            libc::getrusage(who, usage.as_mut_ptr());
            usage.assume_init()
        };
        let seconds = |t: libc::timeval| t.tv_sec as f64 + t.tv_usec as f64 / 1e6;
        Usage {
            cpu: seconds(usage.ru_utime) + seconds(usage.ru_stime),
            // Linux la da en KiB.
            memory: usage.ru_maxrss as f64 * 1024.0,
        }
    })
}
