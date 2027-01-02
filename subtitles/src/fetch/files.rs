//! Lectura acotada y escritura que sobrevive a un corte de luz.

use std::fs::{self, File, OpenOptions, Permissions};
use std::io::{self, Read, Write};
use std::os::unix::fs::{OpenOptionsExt, PermissionsExt};
use std::path::Path;

use serde::de::DeserializeOwned;

use super::Result;

pub fn read_limited(path: &Path, limit: u64) -> io::Result<Vec<u8>> {
    let mut data = Vec::new();
    File::open(path)?.take(limit + 1).read_to_end(&mut data)?;
    if data.len() as u64 > limit {
        return Err(io::Error::other("el archivo es demasiado grande"));
    }
    Ok(data)
}

/// Lee un archivo de credenciales en JSON. El error nombra el archivo, nunca su contenido.
pub fn read_json<T: DeserializeOwned>(path: &Path) -> Result<T> {
    let name = path.display();
    let data =
        read_limited(path, 64 * 1024).map_err(|e| format!("no se puede leer {name}: {e}"))?;
    serde_json::from_slice(&data).map_err(|_| format!("{name} no tiene el formato esperado"))
}

/// Sustituye `path` de una vez, solo legible por su dueño. Se sincronizan el archivo y el
/// directorio: sin lo segundo el renombrado puede perderse.
pub fn write_atomic(path: &Path, data: &[u8]) -> Result<()> {
    let write = || -> io::Result<()> {
        let mut new = path.as_os_str().to_owned();
        new.push(".nuevo");
        match fs::remove_file(&new) {
            Err(e) if e.kind() != io::ErrorKind::NotFound => return Err(e),
            _ => {}
        }
        let mut file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(&new)?;
        file.write_all(data)?;
        file.sync_all()?;
        fs::rename(&new, path)?;
        sync_parent(path)
    };
    write().map_err(|e| format!("no se puede escribir {}: {e}", path.display()))
}

/// Como `write_atomic` pero legible por todos y sin sincronizar: las métricas las lee otro
/// usuario y se vuelven a escribir enseguida.
pub fn write_public(path: &Path, data: &[u8]) -> io::Result<()> {
    let mut new = path.as_os_str().to_owned();
    new.push(".nuevo");
    match fs::remove_file(&new) {
        Err(e) if e.kind() != io::ErrorKind::NotFound => return Err(e),
        _ => {}
    }
    let mut file = OpenOptions::new().write(true).create_new(true).open(&new)?;
    // Aparte de la creación, donde la umask puede recortarlos.
    file.set_permissions(Permissions::from_mode(0o644))?;
    file.write_all(data)?;
    fs::rename(&new, path)
}

pub fn sync_parent(path: &Path) -> io::Result<()> {
    let parent = match path.parent() {
        Some(p) if !p.as_os_str().is_empty() => p,
        _ => Path::new("."),
    };
    File::open(parent)?.sync_all()
}
