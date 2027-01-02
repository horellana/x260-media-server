//! El addon público "OpenSubtitles v3" de Stremio, sin cuenta ni clave. No es una API pensada
//! para otros programas y puede cambiar.

use std::collections::BTreeSet;
use std::time::Duration;

use serde_json::Value;

use super::{fetch, search_failed, Candidate, Down, Download, Limits, Query, Source, Title};
use crate::fetch::http::{Http, Method, Reply, Request};
use crate::fetch::jellyfin::ProviderId;
use crate::fetch::{Options, Result};

const DOMAIN: &str = "strem.io";
/// Trae todos los idiomas juntos: unas 250 entradas y 80 KB.
const SEARCH_LIMIT: u64 = 4 * 1024 * 1024;
const ID_LIMIT: usize = 128;
/// Separación entre peticiones: es un servidor público.
const PACE: Duration = Duration::from_secs(1);

struct Stremio<'a> {
    http: &'a Http<'a>,
}

pub fn open<'a>(_: &Options, http: &'a Http<'a>) -> Result<Option<Box<dyn Source + 'a>>> {
    Ok(Some(Box::new(Stremio { http })))
}

/// Español, de cualquier región. El estonio es "est".
fn spanish(language: &str) -> bool {
    let language = language.to_ascii_lowercase();
    matches!(language.as_str(), "es" | "spa" | "spl" | "spn")
        || language.starts_with("es-")
        || language.starts_with("spa-")
}

/// Las palabras de un nombre, separadas y rodeadas por un espacio, para buscar unas en otras.
fn words(name: &str) -> String {
    let words: Vec<&str> = name
        .split(|c: char| !c.is_alphanumeric())
        .filter(|w| !w.is_empty())
        .collect();
    if words.is_empty() {
        return String::new();
    }
    format!(" {} ", words.join(" ").to_lowercase())
}

/// Si la entrada dice ser de otro episodio. Sin ese dato, o con 0 y 0, no dice nada.
fn other_episode(entry: &Value, episode: (i64, i64)) -> bool {
    match (entry["season"].as_i64(), entry["episode"].as_i64()) {
        (Some(0), Some(0)) => false,
        (season, number) => {
            season.is_some_and(|s| s != episode.0) || number.is_some_and(|n| n != episode.1)
        }
    }
}

/// Las entradas en español que valen, sin repetir. Antes las del mismo grupo que el archivo,
/// luego las del mismo formato y, si no, en el orden del servicio. Es solo el orden de
/// prueba: lo sincronizado lo decide el alineador.
fn candidates(entries: &[Value], query: &Query, title: &Title) -> Vec<Candidate> {
    let file = words(&query.file_name);
    let mut seen = BTreeSet::new();
    let mut found: Vec<((bool, bool), Candidate)> = entries
        .iter()
        .filter_map(|entry| {
            let id = entry["id"].as_str()?;
            let url = entry["url"].as_str()?;
            if !spanish(entry["lang"].as_str()?)
                || id.is_empty()
                || id.len() > ID_LIMIT
                || title.episode.is_some_and(|e| other_episode(entry, e))
                || !seen.insert(id)
            {
                return None;
            }
            let differs = |field: &str| {
                let words = words(entry[field].as_str().unwrap_or(""));
                words.is_empty() || !file.contains(&words)
            };
            let order = (differs("releaseGroup"), differs("releaseFormat"));
            let candidate = Candidate {
                id: id.to_owned(),
                last_resort: false,
                hearing_impaired: false,
                locator: url.to_owned(),
            };
            Some((order, candidate))
        })
        .collect();
    found.sort_by_key(|c| c.0);
    found.into_iter().map(|c| c.1).collect()
}

impl Source for Stremio<'_> {
    fn name(&self) -> &'static str {
        "stremio"
    }

    /// El servicio no pone cuota: el tope y la pausa son cortesía.
    fn limits(&self) -> Limits {
        Limits {
            daily: Some(150),
            reserve: 10,
        }
    }

    /// Solo por el identificador de IMDb.
    fn search(&mut self, query: &Query) -> std::result::Result<Option<Vec<Candidate>>, Down> {
        let Some(title) = &query.title else {
            return Ok(None);
        };
        let ProviderId::Imdb(id) = title.id else {
            return Ok(None);
        };
        let what = match title.episode {
            None => format!("movie/tt{id:07}"),
            Some((season, number)) => format!("series/tt{id:07}:{season}:{number}"),
        };
        self.http.settings.sleep(PACE);
        let reply = self
            .http
            .retrying(&Request {
                method: Method::Get,
                url: &format!("{}/subtitles/{what}.json", self.http.settings.stremio_url),
                headers: &[],
                body: None,
                limit: SEARCH_LIMIT,
            })
            .ok();
        let answer = reply
            .as_ref()
            .filter(|r| r.ok())
            .and_then(Reply::json::<Value>);
        match answer.as_ref().and_then(|a| a["subtitles"].as_array()) {
            Some(entries) => Ok(Some(candidates(entries, query, title))),
            None => Err(search_failed("stremio", "Stremio", reply.as_ref())),
        }
    }

    fn download(&mut self, candidate: &Candidate) -> Download {
        self.http.settings.sleep(PACE);
        Download {
            usage: None,
            content: fetch(self.http, DOMAIN, &candidate.locator),
        }
    }
}
