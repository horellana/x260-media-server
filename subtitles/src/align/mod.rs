//! `align --ffmpeg RUTA VIDEO ENTRADA.srt SALIDA.srt`: ajusta los tiempos de un SRT al audio.
//!
//! Salida 0 con un JSON {"confident","score","agree","evidence","contradiction","coverage"}; 2 si el SRT no
//! vale (se descarta el candidato); 3 ante un fallo técnico (se reintenta el vídeo).

mod audio;
mod srt;
mod sync;

use std::ffi::OsString;
use std::fs::File;
use std::io::{Read, Write};
use std::path::PathBuf;
use std::process::ExitCode;

const EXIT_BAD_SRT: u8 = 2;
const EXIT_TECHNICAL: u8 = 3;

enum Failure {
    BadSrt(String),
    Technical(String),
}

pub fn main(args: impl Iterator<Item = OsString>) -> ExitCode {
    let (code, message) = match run(args) {
        Ok(()) => return ExitCode::SUCCESS,
        Err(Failure::BadSrt(message)) => (EXIT_BAD_SRT, message),
        Err(Failure::Technical(message)) => (EXIT_TECHNICAL, message),
    };
    eprintln!("jellyfin-subtitles align: {message}");
    ExitCode::from(code)
}

fn run(args: impl Iterator<Item = OsString>) -> Result<(), Failure> {
    let args: Vec<OsString> = args.collect();
    let [_, ffmpeg, video, input, output] = <[OsString; 5]>::try_from(args)
        .ok()
        .filter(|a| a[0] == "--ffmpeg")
        .ok_or_else(|| {
            Failure::Technical("uso: align --ffmpeg RUTA VIDEO ENTRADA.srt SALIDA.srt".into())
        })?;

    // Primero el subtítulo: si no vale, no merece la pena decodificar el audio.
    let mut data = Vec::new();
    File::open(&input)
        .and_then(|f| f.take(srt::MAX_BYTES + 1).read_to_end(&mut data))
        .map_err(|e| Failure::Technical(format!("no se puede leer el subtítulo: {e}")))?;
    let mut cues = srt::parse(&data).map_err(Failure::BadSrt)?;

    let speech =
        audio::speech(&PathBuf::from(ffmpeg), &PathBuf::from(video)).map_err(Failure::Technical)?;
    // Sin pista de audio no hay nada con qué comparar: señal vacía y tiempos originales.
    let times: Vec<(f64, f64)> = cues
        .iter()
        .map(|c| (c.start as f64 / 1000.0, c.end as f64 / 1000.0))
        .collect();
    let verdict = sync::align(&speech.unwrap_or_default(), &times);

    if verdict.confident {
        let mut previous = 0;
        for (cue, &(start, end)) in cues.iter_mut().zip(&verdict.times) {
            // Al mover, ningún tiempo puede quedar negativo, cruzado o desordenado.
            cue.start = ((start * 1000.0).round() as i64).max(previous);
            cue.end = ((end * 1000.0).round() as i64).max(cue.start + 1);
            previous = cue.start;
        }
    }
    File::create(&output)
        .and_then(|mut f| f.write_all(srt::render(&cues).as_bytes()))
        .map_err(|e| Failure::Technical(format!("no se puede escribir la salida: {e}")))?;
    writeln!(
        std::io::stdout(),
        "{{\"confident\": {}, \"score\": {:.4}, \"agree\": {:.3}, \"evidence\": {:.2}, \
         \"contradiction\": {:.2}, \"coverage\": {:.3}}}",
        verdict.confident,
        verdict.score,
        verdict.agree,
        verdict.evidence,
        verdict.contradiction,
        verdict.coverage
    )
    .map_err(|e| Failure::Technical(format!("no se puede escribir el resultado: {e}")))
}
