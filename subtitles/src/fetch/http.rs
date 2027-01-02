//! Cliente HTTP con plazos, respuestas acotadas y reintentos solo para lo repetible.

use std::hash::{BuildHasher, Hasher, RandomState};
use std::time::Duration;

use ureq::tls::{RootCerts, TlsConfig, TlsProvider};
use ureq::Agent;

use super::hooks::Settings;

const ATTEMPTS: u32 = 4;
/// Si el servidor pide esperar más, se deja para otra pasada.
const MAX_RETRY_AFTER: u64 = 120;

#[derive(Clone, Copy, PartialEq)]
pub enum Method {
    Get,
    Post,
    Delete,
}

/// Fallo sin respuesta utilizable. No conserva el detalle de `ureq`, que puede llevar la
/// dirección completa.
#[derive(Debug)]
pub enum Error {
    Network,
    TooLarge,
}

pub struct Reply {
    pub status: u16,
    pub body: Vec<u8>,
    /// Segundos que el servidor pide esperar.
    pub retry_after: Option<u64>,
}

impl Reply {
    pub fn ok(&self) -> bool {
        (200..300).contains(&self.status)
    }

    pub fn json<T: serde::de::DeserializeOwned>(&self) -> Option<T> {
        serde_json::from_slice(&self.body).ok()
    }
}

pub struct Request<'a> {
    pub method: Method,
    pub url: &'a str,
    pub headers: &'a [(&'a str, &'a str)],
    /// Cuerpo JSON.
    pub body: Option<&'a [u8]>,
    /// Tamaño máximo de la respuesta.
    pub limit: u64,
}

pub struct Http<'a> {
    agent: Agent,
    pub settings: &'a Settings,
}

impl<'a> Http<'a> {
    pub fn new(settings: &'a Settings) -> Self {
        let timeout = Some(settings.timeout);
        let tls = TlsConfig::builder()
            .provider(TlsProvider::NativeTls)
            // El almacén del sistema (y SSL_CERT_FILE), no raíces compiladas.
            .root_certs(RootCerts::PlatformVerifier)
            .build();
        let config = Agent::config_builder()
            .tls_config(tls)
            .http_status_as_error(false)
            // Ninguna redirección: podría llevar las credenciales a otro equipo.
            .max_redirects(0)
            .max_redirects_will_error(false)
            .proxy(None)
            // Sin reutilizar conexiones, una petición nunca se repite por su cuenta.
            .max_idle_connections(0)
            .user_agent(super::USER_AGENT)
            .timeout_global(Some(settings.deadline))
            .timeout_resolve(timeout)
            .timeout_connect(timeout)
            .timeout_send_request(timeout)
            .timeout_send_body(timeout)
            .timeout_recv_response(timeout)
            .timeout_recv_body(timeout)
            .build();
        Self {
            agent: config.into(),
            settings,
        }
    }

    /// Un solo intento: para lo que no se puede repetir sin más.
    pub fn once(&self, request: &Request) -> Result<Reply, Error> {
        let mut builder = ureq::http::Request::builder()
            .method(match request.method {
                Method::Get => "GET",
                Method::Post => "POST",
                Method::Delete => "DELETE",
            })
            .uri(request.url);
        for (name, value) in request.headers {
            builder = builder.header(*name, *value);
        }
        if request.body.is_some() {
            builder = builder.header("Content-Type", "application/json");
        }
        let response = match (request.method, request.body) {
            (Method::Post, body) => builder
                .body(body.unwrap_or_default())
                .ok()
                .map(|r| self.agent.run(r)),
            _ => builder.body(()).ok().map(|r| self.agent.run(r)),
        };
        let mut response = response.and_then(|r| r.ok()).ok_or(Error::Network)?;
        let retry_after = response
            .headers()
            .get("retry-after")
            .and_then(|v| v.to_str().ok()?.trim().parse().ok());
        let status = response.status().as_u16();
        let limit = self.settings.max_response.unwrap_or(request.limit);
        let body = response
            .body_mut()
            .with_config()
            .limit(limit)
            .read_to_vec()
            .map_err(|e| match e {
                ureq::Error::BodyExceedsLimit(_) => Error::TooLarge,
                _ => Error::Network,
            })?;
        Ok(Reply {
            status,
            body,
            retry_after,
        })
    }

    /// Para operaciones idempotentes: reintenta cortes, 429 y 5xx con espera creciente y
    /// variación aleatoria, para no coincidir con otros clientes.
    pub fn retrying(&self, request: &Request) -> Result<Reply, Error> {
        self.repeat(request, true)
    }

    /// Como `retrying`, pero ante un 429 no se insiste: quien reparte archivos pide parar.
    pub fn download(&self, request: &Request) -> Result<Reply, Error> {
        self.repeat(request, false)
    }

    fn repeat(&self, request: &Request, after_429: bool) -> Result<Reply, Error> {
        let mut attempt = 0;
        loop {
            let result = self.once(request);
            attempt += 1;
            let asked = match &result {
                Ok(r) if (r.status == 429 && after_429) || r.status >= 500 => {
                    r.retry_after.unwrap_or(0)
                }
                Err(Error::Network) => 0,
                _ => return result,
            };
            if attempt == ATTEMPTS || asked > MAX_RETRY_AFTER {
                return result;
            }
            // 1, 2 y 4 s, más hasta la mitad: cada espera es mayor que la anterior.
            let base = f64::from(1 << (attempt - 1));
            let random = RandomState::new().build_hasher().finish() % 1000;
            let wait = base * (1.0 + random as f64 / 2000.0);
            self.settings
                .sleep(Duration::from_secs_f64(wait.max(asked as f64)));
        }
    }
}
