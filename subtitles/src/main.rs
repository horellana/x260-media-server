//! Subtítulos en español sincronizados para Jellyfin. Aquí solo se reparten las subórdenes.

mod align;
mod fetch;

use std::process::ExitCode;

fn main() -> ExitCode {
    let mut args = std::env::args_os().skip(1);
    match args.next().as_deref().and_then(|a| a.to_str()) {
        Some("align") => align::main(args),
        Some(name @ ("run" | "register" | "clean")) => fetch::command(name, args.collect()),
        _ => {
            eprintln!("uso: jellyfin-subtitles align|run|register|clean [argumentos]");
            ExitCode::FAILURE
        }
    }
}
