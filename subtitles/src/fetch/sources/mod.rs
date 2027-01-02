//! Las fuentes de subtítulos.
//!
//! Cada una solo sabe buscar y descargar en su servicio, y con qué límites. Lo demás (orden,
//! topes, pausas, duplicados, alineado, marcado, subida y estado) es común y está en `run`,
//! que no conoce ninguna en concreto. Para añadir otra: un archivo aquí, que implemente
//! `Source`, y una línea en `configured` (con su opción en `OPTIONS` si la necesita).

mod opensubtitles;
mod stremio;

use std::fs::File;
use std::io::{self, Read, Seek, SeekFrom};
use std::path::Path;

use serde_json::json;
use ureq::http::Uri;

use super::http::{Error, Http, Method, Reply, Request};
use super::jellyfin::ProviderId;
use super::journal::{record, Level};
use super::state::Fingerprint;
use super::{Options, Result};

const SUBTITLE_LIMIT: u64 = 2 * 1024 * 1024;

/// Las opciones de `run` que son de las fuentes.
pub const OPTIONS: &[&str] = &["--opensubtitles-file"];

/// Las fuentes configuradas, en el orden en que se consultan.
pub fn configured<'a>(options: &Options, http: &'a Http<'a>) -> Result<Vec<Box<dyn Source + 'a>>> {
    let sources = [
        stremio::open(options, http)?,
        opensubtitles::open(options, http)?,
    ];
    Ok(sources.into_iter().flatten().collect())
}

pub trait Source {
    /// Con él se guarda en el estado: no cambia nunca y no lleva ":".
    fn name(&self) -> &'static str;

    fn limits(&self) -> Limits;

    /// Las credenciales en uso; si el servicio las rechaza, no se vuelven a probar hasta que
    /// cambien.
    fn credentials(&self) -> Option<Fingerprint> {
        None
    }

    /// Antes de cada descarga, lo que no gasta cuota (iniciar sesión). Devuelve el total
    /// diario, si lo dice el servidor.
    fn prepare(&mut self) -> std::result::Result<Option<u32>, Unready> {
        Ok(None)
    }

    /// Los candidatos en español, del mejor al peor y sin identificadores repetidos. `None`
    /// si con esos datos no puede buscar. Cada fuente separa sus peticiones, aquí y al
    /// descargar, para no cargar su servicio.
    fn search(&mut self, query: &Query) -> std::result::Result<Option<Vec<Candidate>>, Down>;

    fn download(&mut self, candidate: &Candidate) -> Download;
}

pub struct Limits {
    /// Tope propio de descargas al día; `None` si la cuota la dicta el servidor.
    pub daily: Option<u32>,
    /// Descargas del día que lo antiguo deja para lo nuevo.
    pub reserve: u32,
}

/// Lo que se sabe de un vídeo.
pub struct Query {
    /// La película o la serie, si tiene identificador.
    pub title: Option<Title>,
    /// El de OpenSubtitles; `None` si el archivo es muy pequeño.
    pub hash: Option<String>,
    /// Sin extensión.
    pub file_name: String,
}

pub struct Title {
    pub id: ProviderId,
    /// Temporada y número si es un episodio; `id` es entonces el de la serie.
    pub episode: Option<(i64, i64)>,
}

pub struct Candidate {
    /// Único en su fuente.
    pub id: String,
    /// Solo si no hay otra cosa (traducción automática).
    pub last_resort: bool,
    pub hearing_impaired: bool,
    /// Lo que la fuente necesita para bajarlo.
    pub locator: String,
}

/// El servicio falla; `retry_after` son los segundos que pide esperar.
pub struct Down {
    pub retry_after: Option<u64>,
}

pub enum Unready {
    /// Contraseña rechazada.
    Rejected,
    Down(Down),
}

pub struct Download {
    /// La cuota según el servidor.
    pub usage: Option<Usage>,
    /// El SRT.
    pub content: std::result::Result<Vec<u8>, Refusal>,
}

pub struct Usage {
    pub remaining: Option<u32>,
    /// Las gastadas hoy.
    pub used: Option<u32>,
    pub reset: Option<f64>,
}

pub enum Refusal {
    /// El enlace o su contenido no valen, o no existe: no tiene sentido repetirlo.
    Unusable,
    /// No dice nada del archivo: la fuente se pausa.
    Passing(Down),
    /// Puede ser solo de este archivo.
    Failed,
    /// Se acabó la cuota.
    Exhausted { reset: Option<f64> },
    /// La sesión ha caducado y la petición no ha gastado cuota.
    Expired,
}

/// Qué dice una respuesta sin el subtítulo: sesión, permisos, plazos, límite de peticiones,
/// redirecciones o servidor caído no son del archivo; otro 4xx sí, y es definitivo. Un 500 u
/// otro error puede ser solo de ese archivo.
fn refusal(status: u16, retry_after: Option<u64>) -> Refusal {
    match status {
        300..=399 | 401 | 403 | 408 | 429 | 502..=504 => Refusal::Passing(Down { retry_after }),
        400..=499 => Refusal::Unusable,
        _ => Refusal::Failed,
    }
}

/// Un aviso de una fuente sin más datos.
fn warn(event: &str, message: &str) {
    record(Level::Warn, event, message, serde_json::Value::Null);
}

/// La búsqueda de `source` no ha dado una respuesta utilizable.
fn search_failed(source: &str, title: &str, reply: Option<&Reply>) -> Down {
    let status = reply.map(|r| r.status);
    let text = status.map_or("sin respuesta".into(), |s| s.to_string());
    record(
        Level::Warn,
        "source_search_failed",
        &format!("la búsqueda en {title} falla ({text})"),
        json!({ "source": source, "status": status }),
    );
    Down {
        retry_after: reply.and_then(|r| r.retry_after),
    }
}

/// Si la dirección es de `domain` o de un subdominio suyo.
fn allowed(http: &Http, domain: &str, uri: &Uri) -> bool {
    let Some(host) = uri.host() else {
        return false;
    };
    let host = host.to_ascii_lowercase();
    let within = |domain: &str| {
        host == domain || host.strip_suffix(domain).is_some_and(|s| s.ends_with('.'))
    };
    // Con usuario en la dirección es fácil confundir a quién se llama.
    !uri.authority().is_some_and(|a| a.as_str().contains('@'))
        && match &http.settings.allowed_hosts {
            Some(hosts) => hosts.iter().any(|d| within(d)),
            None => within(domain),
        }
}

/// Baja el subtítulo de un enlace recibido de fuera, sin credenciales: el servidor de
/// descargas no las necesita.
fn fetch(http: &Http, domain: &str, link: &str) -> std::result::Result<Vec<u8>, Refusal> {
    let uri: Uri = link.parse().map_err(|_| Refusal::Unusable)?;
    let scheme = match uri.scheme_str() {
        Some("https") => true,
        Some("http") => http.settings.allow_http,
        _ => false,
    };
    if !scheme || !allowed(http, domain, &uri) {
        warn(
            "download_link_rejected",
            &format!("se rechaza un enlace de descarga que no es de {domain}"),
        );
        return Err(Refusal::Unusable);
    }
    let reply = http.download(&Request {
        method: Method::Get,
        url: link,
        headers: &[],
        body: None,
        limit: SUBTITLE_LIMIT,
    });
    match reply {
        Ok(r) if r.status == 200 => Ok(r.body),
        Ok(r) => {
            record(
                Level::Warn,
                "download_failed",
                &format!("la descarga responde {}", r.status),
                json!({ "status": r.status }),
            );
            Err(match r.status {
                200..=299 => Refusal::Unusable,
                status => refusal(status, r.retry_after),
            })
        }
        Err(Error::TooLarge) => {
            warn("download_failed", "la descarga es demasiado grande");
            Err(Refusal::Unusable)
        }
        Err(Error::Network) => {
            warn("download_failed", "no se puede bajar el subtítulo");
            Err(Refusal::Passing(Down { retry_after: None }))
        }
    }
}

/// El hash de OpenSubtitles: `size` más la suma de las palabras de 64 bits de los primeros y
/// últimos 64 KiB. `None` si el archivo es más pequeño que un bloque.
pub fn moviehash(path: &Path) -> io::Result<Option<String>> {
    const BLOCK: usize = 65536;
    let mut file = File::open(path)?;
    let size = file.metadata()?.len();
    if size < BLOCK as u64 {
        return Ok(None);
    }
    let mut hash = size;
    let mut block = vec![0; BLOCK];
    for start in [0, size - BLOCK as u64] {
        file.seek(SeekFrom::Start(start))?;
        file.read_exact(&mut block)?;
        for word in block.as_chunks::<8>().0 {
            hash = hash.wrapping_add(u64::from_le_bytes(*word));
        }
    }
    Ok(Some(format!("{hash:016x}")))
}
