//! Lo que se usa de la API de Jellyfin.

use std::collections::BTreeMap;

use serde::de::DeserializeOwned;
use serde::Deserialize;
use serde_json::{json, Value};

use super::http::{Http, Method, Reply, Request};
use super::Result;

/// La marca es también el título con que Jellyfin muestra el subtítulo.
pub const MARK: &str = "posible desfase";
const PAGE: usize = 200;
const LIMIT: u64 = 32 * 1024 * 1024;

/// Un identificador público, como número.
#[derive(Clone, Copy)]
pub enum ProviderId {
    Imdb(u64),
    Tmdb(u64),
}

#[derive(Deserialize)]
#[serde(rename_all = "PascalCase")]
pub struct Item {
    pub id: String,
    #[serde(default)]
    pub name: Option<String>,
    #[serde(default, rename = "Type")]
    pub kind: String,
    #[serde(default)]
    pub path: Option<String>,
    /// Cuándo lo añadió: la fecha de creación del archivo.
    #[serde(default)]
    pub date_created: Option<String>,
    #[serde(default)]
    pub provider_ids: Option<BTreeMap<String, Option<String>>>,
    #[serde(default)]
    pub media_streams: Option<Vec<Stream>>,
    #[serde(default)]
    pub series_id: Option<String>,
    #[serde(default)]
    pub series_name: Option<String>,
    #[serde(default)]
    pub parent_index_number: Option<i64>,
    #[serde(default)]
    pub index_number: Option<i64>,
}

#[derive(Deserialize)]
#[serde(rename_all = "PascalCase")]
pub struct Stream {
    #[serde(default, rename = "Type")]
    pub kind: String,
    #[serde(default)]
    pub language: Option<String>,
    #[serde(default)]
    pub title: Option<String>,
    #[serde(default)]
    pub is_external: bool,
    #[serde(default)]
    pub is_forced: bool,
    #[serde(default)]
    pub is_text_subtitle_stream: Option<bool>,
    #[serde(default)]
    pub index: u32,
}

impl Stream {
    fn is_spanish_subtitle(&self) -> bool {
        let language = self.language.as_deref().unwrap_or("").to_ascii_lowercase();
        self.kind == "Subtitle"
            && (language == "spa" || language == "es" || language.starts_with("es-"))
    }

    pub fn is_marked(&self) -> bool {
        // Jellyfin añade ".0", ".1"... al título si el nombre ya existía.
        let title = self.title.as_deref().unwrap_or("").to_lowercase();
        let title = match title.rsplit_once('.') {
            Some((start, n)) if n.bytes().all(|b| b.is_ascii_digit()) => start,
            _ => &title,
        };
        self.is_external && self.is_spanish_subtitle() && title == MARK
    }

    /// Un subtítulo en español completo, de texto y sin marca: el vídeo no necesita más.
    pub fn is_complete(&self) -> bool {
        self.is_spanish_subtitle()
            && !self.is_forced
            && !self.is_marked()
            && self.is_text_subtitle_stream != Some(false)
    }

    /// Español que solo existe como imagen (PGS).
    pub fn is_image_only(&self) -> bool {
        self.is_spanish_subtitle() && !self.is_forced && self.is_text_subtitle_stream == Some(false)
    }
}

impl Item {
    pub fn streams(&self) -> &[Stream] {
        self.media_streams.as_deref().unwrap_or_default()
    }

    /// Cómo se nombra en los registros: muchos episodios se llaman solo «Episodio 12».
    pub fn label(&self) -> String {
        let name = self.name.as_deref().unwrap_or(&self.id);
        let series = self.series_name.as_deref().map_or("", str::trim);
        match (series, self.parent_index_number, self.index_number) {
            ("", _, _) => name.to_owned(),
            (_, Some(season), Some(number)) => format!("{series} T{season:02}E{number:02}"),
            _ => format!("{series}: {name}"),
        }
    }

    /// Jellyfin lista los vídeos antes de analizarlos, sin pistas todavía.
    pub fn is_analyzed(&self) -> bool {
        self.streams().iter().any(|s| s.kind == "Video")
    }

    /// El identificador de IMDb o, si no, el de TMDB.
    pub fn provider_id(&self) -> Option<ProviderId> {
        let ids = self.provider_ids.as_ref()?;
        let number = |provider: &str| {
            let id = ids.get(provider)?.as_deref()?;
            let number = id.trim_start_matches("tt").parse().ok()?;
            (number > 0).then_some(number)
        };
        number("Imdb")
            .map(ProviderId::Imdb)
            .or_else(|| number("Tmdb").map(ProviderId::Tmdb))
    }
}

/// Los identificadores van en la ruta de las peticiones: solo hexadecimal y guiones.
fn valid_id(id: &str) -> bool {
    !id.is_empty() && id.bytes().all(|b| b.is_ascii_hexdigit() || b == b'-')
}

/// Comprueba que la dirección sea de este equipo: a Jellyfin se le envían contraseñas y la
/// clave de administrador.
pub fn local_url(url: &str) -> Result<String> {
    let url = url.trim_end_matches('/');
    let uri: ureq::http::Uri = url
        .parse()
        .map_err(|_| "la dirección de Jellyfin no es válida".to_owned())?;
    let local = matches!(uri.host(), Some("127.0.0.1" | "localhost" | "[::1]"));
    let scheme = matches!(uri.scheme_str(), Some("http" | "https"));
    if !local || !scheme || uri.authority().is_some_and(|a| a.as_str().contains('@')) {
        return Err("la dirección de Jellyfin debe ser de este equipo".into());
    }
    Ok(url.to_owned())
}

pub struct Jellyfin<'a> {
    http: &'a Http<'a>,
    url: String,
    /// Distinto por orden: Jellyfin guarda una sesión por dispositivo.
    device: &'static str,
    token: Option<String>,
}

impl<'a> Jellyfin<'a> {
    pub fn new(http: &'a Http<'a>, url: String, device: &'static str) -> Self {
        Self {
            http,
            url,
            device,
            token: None,
        }
    }

    pub fn set_token(&mut self, token: String) {
        self.token = Some(token);
    }

    fn authorization(&self) -> String {
        let mut header = format!(
            "MediaBrowser Client=\"jellyfin-subtitles\", Device=\"x260\", DeviceId=\"{}\", Version=\"{}\"",
            self.device,
            env!("CARGO_PKG_VERSION")
        );
        if let Some(token) = &self.token {
            header.push_str(&format!(", Token=\"{token}\""));
        }
        header
    }

    fn send(&self, method: Method, path: &str, body: Option<&Value>) -> Result<Reply> {
        let authorization = self.authorization();
        let body = body.map(Value::to_string);
        let request = Request {
            method,
            url: &format!("{}{path}", self.url),
            headers: &[("Authorization", &authorization)],
            body: body.as_ref().map(String::as_bytes),
            limit: LIMIT,
        };
        // Solo las lecturas se repiten: subir crearía otro archivo y borrar va por índice.
        let reply = match method {
            Method::Get => self.http.retrying(&request),
            _ => self.http.once(&request),
        };
        reply.map_err(|_| "Jellyfin no responde".to_owned())
    }

    /// Envía una petición que debe salir bien. Un 401 no se reintenta con otro inicio de
    /// sesión: termina la orden.
    pub fn request(&self, method: Method, path: &str, body: Option<&Value>) -> Result<Reply> {
        let reply = self.send(method, path, body)?;
        match reply.status {
            401 | 403 => Err(format!(
                "Jellyfin rechaza las credenciales ({})",
                reply.status
            )),
            _ if reply.ok() => Ok(reply),
            status => Err(format!("Jellyfin responde {status}")),
        }
    }

    /// Una petición sobre un solo elemento. `Err` si el fallo es general (no responde o
    /// rechaza la sesión); `Ok(Err)` si solo falla esta, y los demás pueden seguir.
    pub fn alone(&self, method: Method, path: &str) -> Result<std::result::Result<Reply, String>> {
        let reply = self.send(method, path, None)?;
        Ok(match reply.status {
            401 | 403 => {
                return Err(format!(
                    "Jellyfin rechaza las credenciales ({})",
                    reply.status
                ))
            }
            _ if reply.ok() => Ok(reply),
            status => Err(format!("Jellyfin responde {status}")),
        })
    }

    pub fn get<T: DeserializeOwned>(&self, path: &str) -> Result<T> {
        self.request(Method::Get, path, None)?
            .json()
            .ok_or_else(|| "respuesta inesperada de Jellyfin".to_owned())
    }

    /// Inicia sesión y devuelve el usuario.
    pub fn login(&mut self, username: &str, password: &str) -> Result<Value> {
        let body = json!({"Username": username, "Pw": password});
        let reply = self.request(Method::Post, "/Users/AuthenticateByName", Some(&body))?;
        let mut answer: Value = reply.json().unwrap_or_default();
        let token = answer["AccessToken"]
            .as_str()
            .filter(|t| t.bytes().all(|b| b.is_ascii_graphic() && b != b'"'))
            .ok_or("respuesta inesperada de Jellyfin")?;
        self.token = Some(token.to_owned());
        Ok(answer["User"].take())
    }

    /// Cierra la sesión. Si falla no hay nada que hacer: la siguiente del mismo dispositivo
    /// la sustituye.
    pub fn logout(&mut self) {
        if self.token.is_some() {
            let _ = self.send(Method::Post, "/Sessions/Logout", None);
            self.token = None;
        }
    }

    fn page(&self, query: &str) -> Result<(Vec<Item>, usize)> {
        parse_page(&self.request(Method::Get, &format!("/Items?{query}"), None)?)
    }

    /// Todas las películas y episodios.
    pub fn videos(&self, fields: &str) -> Result<Vec<Item>> {
        let mut videos = Vec::new();
        loop {
            let (items, total) = self.page(&format!(
                "Recursive=true&IncludeItemTypes=Movie%2CEpisode&Fields={fields}&StartIndex={}&Limit={PAGE}",
                videos.len()
            ))?;
            let empty = items.is_empty();
            videos.extend(items);
            if empty || videos.len() >= total {
                return Ok(videos);
            }
        }
    }

    /// Un elemento, con los fallos separados como en `alone`.
    pub fn item(
        &self,
        id: &str,
        fields: &str,
    ) -> Result<std::result::Result<Option<Item>, String>> {
        if !valid_id(id) {
            return Ok(Ok(None));
        }
        let path = format!("/Items?Ids={id}&Fields={fields}");
        Ok(self
            .alone(Method::Get, &path)?
            .and_then(|reply| parse_page(&reply))
            .map(|(items, _)| items.into_iter().find(|i| i.id == id)))
    }
}

fn parse_page(reply: &Reply) -> Result<(Vec<Item>, usize)> {
    #[derive(Deserialize)]
    #[serde(rename_all = "PascalCase")]
    struct Page {
        items: Vec<Item>,
        total_record_count: usize,
    }
    let mut page: Page = reply.json().ok_or("respuesta inesperada de Jellyfin")?;
    page.items.retain(|i| valid_id(&i.id));
    Ok((page.items, page.total_record_count))
}
