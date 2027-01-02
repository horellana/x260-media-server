//! OpenSubtitles.com, con la cuenta del usuario.

use std::collections::BTreeMap;
use std::fs;
use std::io;
use std::os::unix::fs::MetadataExt;
use std::time::Duration;

use serde::Deserialize;
use serde_json::{json, Value};
use ureq::http::Uri;

use super::{
    allowed, fetch, refusal, search_failed, warn, Candidate, Down, Download, Limits, Query,
    Refusal, Source, Unready, Usage,
};
use crate::fetch::files::read_limited;
use crate::fetch::http::{Error, Http, Method, Reply, Request};
use crate::fetch::jellyfin::ProviderId;
use crate::fetch::state::Fingerprint;
use crate::fetch::{parse_time, Options, Result};

const DOMAIN: &str = "opensubtitles.com";
/// Todas las variantes de español, ordenadas como exige la API. La variante no influye en
/// cuál gana. POR CONFIRMAR con la API real: los códigos `ea` (Latinoamérica) y `sp`
/// (España).
const LANGUAGES: &str = "ea,es,sp";
const CREDENTIALS_LIMIT: u64 = 64 * 1024;
const API_LIMIT: u64 = 4 * 1024 * 1024;
/// Separación entre peticiones distintas, para no llegar al límite por segundo.
const PACE: Duration = Duration::from_millis(250);

#[derive(Deserialize)]
struct Credentials {
    username: String,
    password: String,
    api_key: String,
}

struct OpenSubtitles<'a> {
    http: &'a Http<'a>,
    credentials: Credentials,
    fingerprint: Fingerprint,
    url: String,
    token: Option<String>,
    /// Descargas diarias de la cuenta, según el último inicio de sesión.
    allowed: Option<u32>,
}

/// Sin archivo de credenciales, o en blanco, no hay cuenta y no se usa. Uno mal escrito solo
/// deja fuera esta fuente.
pub fn open<'a>(options: &Options, http: &'a Http<'a>) -> Result<Option<Box<dyn Source + 'a>>> {
    let file = options.path("--opensubtitles-file")?;
    let unreadable = |e: io::Error| format!("no se puede leer {}: {e}", file.display());
    let metadata = match fs::metadata(&file) {
        Ok(metadata) => metadata,
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(None),
        Err(e) => return Err(unreadable(e)),
    };
    let data = read_limited(&file, CREDENTIALS_LIMIT).map_err(unreadable)?;
    if data.trim_ascii().is_empty() {
        return Ok(None);
    }
    // El error de serde cita el contenido: no se muestra.
    let Ok(credentials) = serde_json::from_slice(&data) else {
        warn(
            "credentials_file_invalid",
            &format!(
                "{} no tiene el formato esperado (username, password y api_key); no se usa OpenSubtitles",
                file.display()
            ),
        );
        return Ok(None);
    };
    Ok(Some(Box::new(OpenSubtitles {
        http,
        credentials,
        fingerprint: Fingerprint {
            modified: (metadata.mtime(), metadata.mtime_nsec()),
            size: metadata.len(),
        },
        url: http.settings.api_url.clone(),
        token: None,
        allowed: None,
    })))
}

/// Un recuento de la respuesta: los negativos son cero.
fn count(value: &Value) -> Option<u32> {
    value
        .as_i64()
        .map(|n| n.clamp(0, i64::from(u32::MAX)) as u32)
}

/// Un resultado de la búsqueda.
struct Entry {
    file_id: u64,
    automatic: bool,
    hash_match: bool,
    downloads: u64,
    hearing_impaired: bool,
}

fn entry(entry: &Value) -> Option<Entry> {
    let attributes = &entry["attributes"];
    let flag = |name: &str| attributes[name].as_bool().unwrap_or(false);
    // Los subtítulos partidos en varios discos no sirven para un solo archivo.
    let [file] = attributes["files"].as_array()?.as_slice() else {
        return None;
    };
    if flag("foreign_parts_only") {
        return None;
    }
    Some(Entry {
        file_id: file["file_id"].as_u64()?,
        automatic: flag("ai_translated") || flag("machine_translated"),
        hash_match: flag("moviehash_match"),
        downloads: attributes["download_count"].as_u64().unwrap_or(0),
        hearing_impaired: flag("hearing_impaired"),
    })
}

impl OpenSubtitles<'_> {
    fn send(
        &self,
        method: Method,
        path: &str,
        body: Option<&Value>,
        retry: bool,
    ) -> std::result::Result<Reply, Error> {
        self.http.settings.sleep(PACE);
        let bearer = self.token.as_ref().map(|t| format!("Bearer {t}"));
        let mut headers = vec![
            ("Api-Key", self.credentials.api_key.as_str()),
            ("Accept", "application/json"),
        ];
        if let Some(bearer) = &bearer {
            headers.push(("Authorization", bearer));
        }
        let body = body.map(Value::to_string);
        let request = Request {
            method,
            url: &format!("{}{path}", self.url),
            headers: &headers,
            body: body.as_ref().map(String::as_bytes),
            limit: API_LIMIT,
        };
        if retry {
            self.http.retrying(&request)
        } else {
            self.http.once(&request)
        }
    }

    /// Busca con los parámetros dados. La API redirige si no van ordenados y en minúsculas.
    fn find(
        &self,
        mut parameters: BTreeMap<&str, String>,
    ) -> std::result::Result<Vec<Entry>, Down> {
        parameters.insert("languages", LANGUAGES.to_owned());
        // Los valores son números, hexadecimal o la lista de idiomas: nada que codificar.
        let query: Vec<String> = parameters
            .iter()
            .map(|(name, value)| format!("{name}={value}"))
            .collect();
        let path = format!("/subtitles?{}", query.join("&"));
        let reply = self.send(Method::Get, &path, None, true).ok();
        let answer = reply
            .as_ref()
            .filter(|r| r.ok())
            .and_then(Reply::json::<Value>);
        match answer.as_ref().and_then(|a| a["data"].as_array()) {
            Some(found) => Ok(found.iter().filter_map(entry).collect()),
            None => Err(search_failed(
                "opensubtitles",
                "OpenSubtitles",
                reply.as_ref(),
            )),
        }
    }

    /// Un solo intento: la API bloquea los inicios de sesión repetidos.
    fn login(&mut self) -> std::result::Result<(), Unready> {
        let down = |retry_after| Unready::Down(Down { retry_after });
        let body = json!({
            "username": self.credentials.username,
            "password": self.credentials.password,
        });
        let reply = self
            .send(Method::Post, "/login", Some(&body), false)
            .map_err(|_| down(None))?;
        if reply.status == 401 || reply.status == 403 {
            return Err(Unready::Rejected);
        }
        let answer: Value = reply
            .json()
            .filter(|_| reply.ok())
            .ok_or_else(|| down(reply.retry_after))?;
        let token = answer["token"]
            .as_str()
            .filter(|t| t.bytes().all(|b| b.is_ascii_graphic()))
            .ok_or_else(|| down(None))?;
        self.token = Some(token.to_owned());
        self.allowed = count(&answer["user"]["allowed_downloads"]);
        if let Some(host) = answer["base_url"].as_str() {
            match self.with_host(host) {
                Some(url) => self.url = url,
                None => warn(
                    "base_url_ignored",
                    "se ignora un base_url que no es de OpenSubtitles",
                ),
            }
        }
        Ok(())
    }

    /// La URL de la API en el equipo `host`, si es uno de los permitidos.
    fn with_host(&self, host: &str) -> Option<String> {
        let plain = |b: u8| b.is_ascii_alphanumeric() || b".-:".contains(&b);
        if !host.bytes().all(plain) {
            return None;
        }
        let default: Uri = self.http.settings.api_url.parse().ok()?;
        let url = format!("{}://{host}{}", default.scheme_str()?, default.path());
        allowed(self.http, DOMAIN, &url.parse().ok()?).then_some(url)
    }
}

impl Source for OpenSubtitles<'_> {
    fn name(&self) -> &'static str {
        "opensubtitles"
    }

    fn limits(&self) -> Limits {
        Limits {
            daily: None,
            reserve: 5,
        }
    }

    fn credentials(&self) -> Option<Fingerprint> {
        Some(Fingerprint { ..self.fingerprint })
    }

    fn prepare(&mut self) -> std::result::Result<Option<u32>, Unready> {
        if self.token.is_none() {
            self.login()?;
        }
        Ok(self.allowed)
    }

    /// Por hash y por identificador: juntos, sin repetir.
    fn search(&mut self, query: &Query) -> std::result::Result<Option<Vec<Candidate>>, Down> {
        let mut searches = Vec::new();
        if let Some(hash) = &query.hash {
            searches.push(BTreeMap::from([("moviehash", hash.clone())]));
        }
        if let Some(title) = &query.title {
            let (name, id) = match (title.id, title.episode) {
                (ProviderId::Imdb(id), None) => ("imdb_id", id),
                (ProviderId::Tmdb(id), None) => ("tmdb_id", id),
                (ProviderId::Imdb(id), Some(_)) => ("parent_imdb_id", id),
                (ProviderId::Tmdb(id), Some(_)) => ("parent_tmdb_id", id),
            };
            let mut parameters = BTreeMap::from([(name, id.to_string())]);
            if let Some((season, number)) = title.episode {
                parameters.insert("season_number", season.to_string());
                parameters.insert("episode_number", number.to_string());
            }
            searches.push(parameters);
        }
        if searches.is_empty() {
            return Ok(None);
        }

        let mut found: BTreeMap<u64, Entry> = BTreeMap::new();
        for parameters in searches {
            for entry in self.find(parameters)? {
                let hash_match = entry.hash_match;
                found.entry(entry.file_id).or_insert(entry).hash_match |= hash_match;
            }
        }
        let mut found: Vec<Entry> = found.into_values().collect();
        found.sort_by_key(|e| (!e.hash_match, u64::MAX - e.downloads));
        Ok(Some(
            found
                .into_iter()
                .map(|e| Candidate {
                    id: e.file_id.to_string(),
                    last_resort: e.automatic,
                    hearing_impaired: e.hearing_impaired,
                    locator: e.file_id.to_string(),
                })
                .collect(),
        ))
    }

    /// Pide un enlace, que gasta cuota y no se repite, y baja lo que diga.
    fn download(&mut self, candidate: &Candidate) -> Download {
        let refused = |refusal| Download {
            usage: None,
            content: Err(refusal),
        };
        let Ok(file_id) = candidate.locator.parse::<u64>() else {
            return refused(Refusal::Unusable);
        };
        let body = json!({ "file_id": file_id });
        let Ok(reply) = self.send(Method::Post, "/download", Some(&body), false) else {
            warn(
                "download_failed",
                "la petición de descarga no tiene respuesta",
            );
            return refused(Refusal::Passing(Down { retry_after: None }));
        };
        let answer: Value = reply.json().unwrap_or_default();
        let reset = answer["reset_time_utc"].as_str().and_then(parse_time);
        match (reply.status, answer["link"].as_str()) {
            (200, Some(link)) => Download {
                usage: Some(Usage {
                    remaining: count(&answer["remaining"]),
                    used: count(&answer["requests"]),
                    reset,
                }),
                content: fetch(self.http, DOMAIN, link),
            },
            (401, _) => {
                self.token = None;
                refused(Refusal::Expired)
            }
            (406, _) => refused(Refusal::Exhausted { reset }),
            (status, _) => {
                warn(
                    "download_failed",
                    &format!("la petición de descarga falla ({status})"),
                );
                // Un 200 sin enlace no dice si es del archivo.
                refused(refusal(status, reply.retry_after))
            }
        }
    }
}
