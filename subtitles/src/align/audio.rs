//! Señal de voz del vídeo: ffmpeg decodifica y aquí solo se guarda un valor por cada 50 ms,
//! así que la memoria no depende de cuánto dure el audio salvo en unos pocos cientos de KB.

use std::collections::VecDeque;
use std::ffi::{OsStr, OsString};
use std::io::{BufRead, BufReader, Read};
use std::path::Path;
use std::process::{Child, ChildStdout, Command, ExitStatus, Stdio};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError};
use std::thread;
use std::time::{Duration, Instant};

const SAMPLE_RATE: usize = 8000;
/// Segundos de cada valor de la señal.
pub const FRAME: f64 = 0.05;
const FRAME_SAMPLES: usize = 400;
/// Nada legítimo dura más de 12 horas.
const MAX_FRAMES: usize = 12 * 3600 * 20;
/// Para el sondeo y la decodificación juntos. Holgado: una película 4K en un disco USB.
const FFMPEG_TIMEOUT: Duration = Duration::from_secs(20 * 60);
/// Ventana de la media que se resta a la energía, a cada lado.
const BACKGROUND_FRAMES: usize = 20 * 20;
/// Tope de la energía respecto al fondo, para que los golpes no pesen más que la voz.
const LEVEL_CLIP: f64 = 1.5;
/// Ventana (1 s) en la que se mide cuánto varía la energía: la voz sube y baja con cada
/// sílaba; la música sostenida y el ruido, mucho menos.
const SYLLABLE_FRAMES: usize = 20;
/// Peso del nivel frente a las dos medidas de variación.
const LEVEL_WEIGHT: f64 = 0.25;
/// Tope de la señal final.
const CLIP: f64 = 1.0;
/// Lo que puede faltar de audio respecto a la duración declarada sin darlo por truncado.
const MISSING_SECONDS: f64 = 60.0;
const MISSING_FRACTION: f64 = 0.1;
/// Lo que dice ffmpeg al encontrar un archivo cortado, aunque termine con 0.
const TRUNCATED: [&str; 2] = ["File ended prematurely", "partial file"];
const LOG_HEAD_BYTES: usize = 256 * 1024;
const LOG_TAIL_LINES: usize = 8;

/// `None` si el vídeo no tiene audio.
pub fn speech(ffmpeg: &Path, video: &Path) -> Result<Option<Vec<f32>>, String> {
    let deadline = Instant::now() + timeout();
    let mut input = OsString::from("file:");
    input.push(video);

    // Sin salida, ffmpeg describe las pistas y termina con 1.
    let args: [&OsStr; 4] = [
        "-nostdin".as_ref(),
        "-hide_banner".as_ref(),
        "-i".as_ref(),
        &input,
    ];
    let (_, probe) = run(ffmpeg, &args, deadline, |_| Ok(()))?;
    if !probe.head.contains("Input #0") {
        return Err(format!("ffmpeg no abre el vídeo: {}", probe.tail()));
    }
    let Some(track) = default_audio(&probe.head) else {
        return Ok(None);
    };

    let map = format!("0:a:{track}");
    // A mono antes de filtrar; aresample rellena huecos para no perder la posición.
    let filter = "aformat=channel_layouts=mono,highpass=f=250,lowpass=f=3000,\
                  aresample=async=1000:first_pts=0";
    let rate = SAMPLE_RATE.to_string();
    let before = ["-nostdin", "-hide_banner", "-v", "warning", "-i"].map(OsStr::new);
    let after = [
        "-map", &map, "-vn", "-sn", "-dn", "-af", filter, "-ac", "1", "-ar", &rate, "-f", "s16le",
        "-",
    ]
    .map(OsStr::new);
    let args = [&before[..], &[&input], &after[..]].concat();

    let mut energy = Energy::default();
    let (status, log) = run(ffmpeg, &args, deadline, |bytes| energy.push(bytes))?;
    if !status.success() {
        return Err(format!("ffmpeg falló ({status}): {}", log.tail()));
    }
    if log.truncated {
        return Err(format!("el vídeo está truncado: {}", log.tail()));
    }
    let decoded = energy.frames.len() as f64 * FRAME;
    if let Some(declared) = duration(&probe.head) {
        if declared - decoded > MISSING_SECONDS.max(MISSING_FRACTION * declared) {
            return Err(format!(
                "audio incompleto: {decoded:.0} s de {declared:.0} s"
            ));
        }
    }
    Ok(Some(voicing(&energy.frames)))
}

fn timeout() -> Duration {
    // Solo para las pruebas: no existe en el binario de producción.
    #[cfg(feature = "test-hooks")]
    if let Some(seconds) = std::env::var("SUBTITLES_FFMPEG_TIMEOUT")
        .ok()
        .and_then(|v| v.parse().ok())
    {
        return Duration::from_secs(seconds);
    }
    FFMPEG_TIMEOUT
}

/// Número, entre las pistas de audio, de la predeterminada (o la primera).
fn default_audio(probe: &str) -> Option<usize> {
    let tracks: Vec<&str> = probe
        .lines()
        .map(str::trim_start)
        .filter(|l| l.starts_with("Stream #0:") && l.contains(": Audio:"))
        .collect();
    let chosen = tracks.iter().position(|l| l.contains("(default)"));
    (!tracks.is_empty()).then(|| chosen.unwrap_or(0))
}

fn duration(probe: &str) -> Option<f64> {
    let line = probe
        .lines()
        .find_map(|l| l.trim_start().strip_prefix("Duration: "))?;
    let mut parts = line.split(',').next()?.split(':');
    let hours: f64 = parts.next()?.parse().ok()?;
    let minutes: f64 = parts.next()?.parse().ok()?;
    let seconds: f64 = parts.next()?.parse().ok()?;
    Some(hours * 3600.0 + minutes * 60.0 + seconds)
}

/// Energía (logaritmo del valor eficaz) de cada tramo, calculada según llega el PCM.
#[derive(Default)]
struct Energy {
    frames: Vec<f32>,
    sum: f64,
    samples: usize,
    /// Byte suelto de una muestra partida entre dos bloques.
    half: Option<u8>,
}

impl Energy {
    fn push(&mut self, bytes: &[u8]) -> Result<(), String> {
        for &byte in bytes {
            let Some(low) = self.half.take() else {
                self.half = Some(byte);
                continue;
            };
            let sample = f64::from(i16::from_le_bytes([low, byte]));
            self.sum += sample * sample;
            self.samples += 1;
            if self.samples == FRAME_SAMPLES {
                if self.frames.len() == MAX_FRAMES {
                    return Err("el audio dura más de 12 horas".into());
                }
                let rms = (self.sum / FRAME_SAMPLES as f64).sqrt();
                self.frames.push((rms + 10.0).ln() as f32);
                self.sum = 0.0;
                self.samples = 0;
            }
        }
        Ok(())
    }
}

/// Cuánto se parece cada tramo a voz: variación de la energía (desviación y saltos entre
/// tramos seguidos) más un poco de nivel, todo respecto a lo que lo rodea. En los ocho
/// títulos de calibración distingue bastante mejor que la energía sola (área bajo la curva
/// ROC media de 0,76 frente a 0,63, contra sus subtítulos incrustados).
fn voicing(energy: &[f32]) -> Vec<f32> {
    let energy: Vec<f64> = energy.iter().map(|&e| f64::from(e)).collect();
    let jumps: Vec<f64> = energy
        .iter()
        .scan(energy.first().copied().unwrap_or(0.0), |previous, &e| {
            let jump = (e - *previous).abs();
            *previous = e;
            Some(jump)
        })
        .collect();
    let squares: Vec<f64> = energy.iter().map(|e| e * e).collect();
    let mean = moving_mean(&energy, SYLLABLE_FRAMES);
    let square = moving_mean(&squares, SYLLABLE_FRAMES);
    let jump = moving_mean(&jumps, SYLLABLE_FRAMES);
    let level = remove_background(&energy, LEVEL_CLIP);
    let mixed: Vec<f64> = (0..energy.len())
        .map(|i| {
            let deviation = (square[i] - mean[i] * mean[i]).max(0.0).sqrt();
            deviation + jump[i] + LEVEL_WEIGHT * level[i]
        })
        .collect();
    remove_background(&mixed, CLIP)
        .iter()
        .map(|&v| v as f32)
        .collect()
}

/// Media centrada de `width` valores, repitiendo los extremos.
fn moving_mean(values: &[f64], width: usize) -> Vec<f64> {
    let Some(last) = values.len().checked_sub(1) else {
        return Vec::new();
    };
    let at = |i: usize| values[i.saturating_sub(width / 2).min(last)];
    let mut sum: f64 = (0..width).map(at).sum();
    (0..=last)
        .map(|i| {
            let mean = sum / width as f64;
            sum += at(i + width) - at(i);
            mean
        })
        .collect()
}

/// Resta el nivel de fondo (media móvil de 40 s) y recorta.
fn remove_background(values: &[f64], clip: f64) -> Vec<f64> {
    values
        .iter()
        .zip(moving_mean(values, 2 * BACKGROUND_FRAMES))
        .map(|(value, background)| (value - background).clamp(-clip, clip))
        .collect()
}

/// Lo que ffmpeg escribe en stderr, sin guardarlo entero.
#[derive(Default)]
struct Log {
    head: String,
    tail: VecDeque<String>,
    truncated: bool,
}

impl Log {
    fn read(stream: impl Read) -> Log {
        let mut reader = BufReader::new(stream);
        let mut log = Log::default();
        let mut line = Vec::new();
        loop {
            line.clear();
            // Acotado también dentro de cada línea.
            match (&mut reader).take(4096).read_until(b'\n', &mut line) {
                Ok(0) | Err(_) => return log,
                Ok(_) => {}
            }
            let line = String::from_utf8_lossy(&line);
            log.truncated |= TRUNCATED.iter().any(|mark| line.contains(mark));
            if log.head.len() < LOG_HEAD_BYTES {
                log.head.push_str(&line);
            }
            if log.tail.len() == LOG_TAIL_LINES {
                log.tail.pop_front();
            }
            log.tail.push_back(line.trim_end().to_owned());
        }
    }

    fn tail(&self) -> String {
        self.tail.iter().cloned().collect::<Vec<_>>().join(" | ")
    }
}

/// Mata y recoge el proceso por cualquier camino de salida.
struct Running(Child);

impl Drop for Running {
    fn drop(&mut self) {
        // Si ya terminó, las dos fallan sin consecuencias.
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

fn forward(mut stdout: ChildStdout) -> Receiver<std::io::Result<Vec<u8>>> {
    // Cola corta: ffmpeg espera si aquí no se da abasto.
    let (send, receive) = mpsc::sync_channel(4);
    thread::spawn(move || loop {
        let mut block = vec![0; 64 * 1024];
        let read = match stdout.read(&mut block) {
            Ok(0) => return,
            Ok(n) => {
                block.truncate(n);
                Ok(block)
            }
            Err(e) => Err(e),
        };
        let failed = read.is_err();
        if send.send(read).is_err() || failed {
            return;
        }
    });
    receive
}

/// Ejecuta ffmpeg entregando su stdout por bloques. Los hilos que leen no se esperan: si
/// algo retuviera las tuberías, el plazo se cumple igual.
fn run(
    program: &Path,
    args: &[&OsStr],
    deadline: Instant,
    mut consume: impl FnMut(&[u8]) -> Result<(), String>,
) -> Result<(ExitStatus, Log), String> {
    let mut child = Running(
        Command::new(program)
            .args(args)
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .map_err(|e| format!("no se puede ejecutar ffmpeg: {e}"))?,
    );
    let (Some(stdout), Some(stderr)) = (child.0.stdout.take(), child.0.stderr.take()) else {
        return Err("ffmpeg sin tuberías".into());
    };
    let blocks = forward(stdout);
    let (send_log, log) = mpsc::channel();
    thread::spawn(move || send_log.send(Log::read(stderr)));

    let late = || "ffmpeg no ha terminado a tiempo".to_owned();
    let left = || deadline.saturating_duration_since(Instant::now());
    loop {
        match blocks.recv_timeout(left()) {
            // Se comprueba también aquí: con datos sin parar, recv_timeout nunca vence.
            Ok(_) if left().is_zero() => return Err(late()),
            Ok(Ok(block)) => consume(&block)?,
            Ok(Err(e)) => return Err(format!("no se puede leer de ffmpeg: {e}")),
            Err(RecvTimeoutError::Timeout) => return Err(late()),
            Err(RecvTimeoutError::Disconnected) => break,
        }
    }
    let log = log.recv_timeout(left()).map_err(|_| late())?;
    loop {
        match child.0.try_wait() {
            Ok(Some(status)) => return Ok((status, log)),
            Ok(None) if !left().is_zero() => thread::sleep(Duration::from_millis(10)),
            Ok(None) => return Err(late()),
            Err(e) => return Err(format!("no se puede esperar a ffmpeg: {e}")),
        }
    }
}
