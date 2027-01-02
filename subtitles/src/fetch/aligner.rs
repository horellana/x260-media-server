//! Ejecuta `align` en un proceso aparte, con límite de tiempo y de memoria: analiza audio y
//! subtítulos de fuera, y un fallo suyo no debe llevarse por delante la pasada.

use std::io::Read;
use std::os::unix::process::CommandExt;
use std::path::Path;
use std::process::{Child, Command, ExitStatus, Stdio};
use std::sync::{mpsc, Mutex, MutexGuard, PoisonError};
use std::thread;
use std::time::{Duration, Instant};

use rustix::process::{kill_process_group, prlimit, Pid, Resource, Rlimit, Signal};
use serde::Deserialize;
use serde_json::Value;

use super::hooks::Settings;
use super::journal::{record, Level};
use super::metrics;

/// Memoria de datos de cada proceso (el alineador y ffmpeg). Muy por encima de lo que usan.
const MEMORY: u64 = 1024 * 1024 * 1024;

/// Grupo del alineador en marcha, para que el límite del proceso no lo deje vivo.
static RUNNING: Mutex<Option<Pid>> = Mutex::new(None);

fn running() -> MutexGuard<'static, Option<Pid>> {
    RUNNING.lock().unwrap_or_else(PoisonError::into_inner)
}

/// Termina el proceso, con el alineador y ffmpeg, si pasado `limit` sigue en marcha. Lo
/// aplica el propio programa porque matarlo desde fuera solo alcanza al envoltorio del
/// contenedor. El estado se escribe de una vez, así que salir en cualquier momento no lo rompe.
pub fn limit_process(settings: &Settings, limit: Duration) {
    // La hora para las métricas; las pruebas la inyectan.
    let clock = settings.clone();
    thread::spawn(move || {
        thread::sleep(limit);
        // Con el cerrojo hasta salir no puede arrancar otro.
        let running = running();
        if let Some(group) = *running {
            let _ = kill_process_group(group, Signal::KILL);
        }
        record(
            Level::Error,
            "time_limit",
            "se ha superado el tiempo límite; se interrumpe",
            Value::Null,
        );
        metrics::abort(clock.now());
        std::process::exit(1);
    });
}

#[derive(Deserialize)]
pub struct Verdict {
    pub confident: bool,
    pub score: f64,
}

/// Lo que guarda del stderr del alineador.
const ERRORS: u64 = 64 * 1024;

pub enum Outcome {
    Aligned(Verdict),
    /// El subtítulo no vale.
    Invalid,
    /// Fallo del equipo o del vídeo: no se culpa al candidato.
    Failed,
}

pub fn align(
    settings: &Settings,
    ffmpeg: &Path,
    video: &Path,
    source: &Path,
    target: &Path,
) -> (Outcome, String) {
    let own = Path::new("/proc/self/exe");
    let mut command = Command::new(settings.aligner.as_deref().unwrap_or(own));
    if settings.aligner.is_none() {
        command.arg("align");
    }
    command
        .arg("--ffmpeg")
        .arg(ffmpeg)
        .args([video, source, target])
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        // Lo suyo y lo de ffmpeg van al registro, dentro de un campo.
        .stderr(Stdio::piped())
        // Grupo propio, para poder matar también a ffmpeg.
        .process_group(0);
    let mut group = running();
    let Ok(mut child) = command.spawn() else {
        return (Outcome::Failed, "no se puede ejecutar el alineador".into());
    };
    *group = Some(Pid::from_child(&child));
    drop(group);
    let text = drain(child.stdout.take());
    let errors = drain(child.stderr.take());
    let status = wait(&mut child, settings.align_timeout);
    *running() = None;
    let text = text.recv_timeout(Duration::from_secs(5));
    let errors = errors
        .recv_timeout(Duration::from_secs(5))
        .unwrap_or_default();
    let errors = String::from_utf8_lossy(&errors).trim().to_owned();
    let outcome = match status.and_then(|s| s.code()) {
        Some(0) => match text.ok().and_then(|t| serde_json::from_slice(&t).ok()) {
            Some(verdict) if target.is_file() => Outcome::Aligned(verdict),
            _ => Outcome::Failed,
        },
        Some(2) => Outcome::Invalid,
        _ => Outcome::Failed,
    };
    (outcome, errors)
}

/// Lee una tubería del hijo en otro hilo, hasta el final para no bloquearlo, y guarda el
/// principio.
fn drain(pipe: Option<impl Read + Send + 'static>) -> mpsc::Receiver<Vec<u8>> {
    let (sender, receiver) = mpsc::channel();
    thread::spawn(move || {
        let mut kept = Vec::new();
        if let Some(mut pipe) = pipe {
            let _ = (&mut pipe).take(ERRORS).read_to_end(&mut kept);
            let _ = std::io::copy(&mut pipe, &mut std::io::sink());
        }
        let _ = sender.send(kept);
    });
    receiver
}

/// Espera al hijo dentro del plazo. Al volver, él y su grupo están muertos y recogido.
fn wait(child: &mut Child, limit: Duration) -> Option<ExitStatus> {
    let pid = Pid::from_child(child);
    let memory = Rlimit {
        current: Some(MEMORY),
        maximum: Some(MEMORY),
    };
    // Puesto desde fuera en cuanto arranca: lo heredan sus hijos.
    let limited = prlimit(Some(pid), Resource::Data, memory).is_ok();
    let began = Instant::now();
    let status = loop {
        match child.try_wait() {
            Ok(Some(status)) => break Some(status),
            Ok(None) if limited && began.elapsed() < limit => {
                thread::sleep(Duration::from_millis(20));
            }
            _ => break None,
        }
    };
    // Mientras quede alguien en el grupo, su número no se reutiliza.
    let _ = kill_process_group(pid, Signal::KILL);
    if status.is_none() {
        let _ = child.kill();
        let _ = child.wait();
    }
    status
}
