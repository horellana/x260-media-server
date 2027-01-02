//! Lo que las pruebas pueden sustituir. Sin la feature `test-hooks` no se lee ninguna
//! variable de entorno: el código que lo haría ni siquiera se compila.

use std::path::PathBuf;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

#[derive(Clone)]
pub struct Settings {
    pub api_url: String,
    pub stremio_url: String,
    /// Solo en las pruebas: sustituye a los dominios permitidos de todas las fuentes.
    pub allowed_hosts: Option<Vec<String>>,
    pub allow_http: bool,
    /// Alineador distinto del propio ejecutable.
    pub aligner: Option<PathBuf>,
    /// Plazo de cada operación de red y de la petición completa.
    pub timeout: Duration,
    pub deadline: Duration,
    /// Sustituye a todos los límites de tamaño de las respuestas.
    pub max_response: Option<u64>,
    pub align_timeout: Duration,
    /// Límite de toda la pasada: vencido, el proceso termina.
    pub pass_limit: Duration,
    #[cfg(feature = "test-hooks")]
    clock: Option<PathBuf>,
}

impl Settings {
    fn production() -> Self {
        Self {
            api_url: "https://api.opensubtitles.com/api/v1".into(),
            stremio_url: "https://opensubtitles-v3.strem.io".into(),
            allowed_hosts: None,
            allow_http: false,
            aligner: None,
            timeout: Duration::from_secs(30),
            deadline: Duration::from_secs(90),
            max_response: None,
            align_timeout: Duration::from_secs(30 * 60),
            pass_limit: Duration::from_secs(8 * 3600),
            #[cfg(feature = "test-hooks")]
            clock: None,
        }
    }

    #[cfg(not(feature = "test-hooks"))]
    pub fn load() -> Self {
        Self::production()
    }

    #[cfg(feature = "test-hooks")]
    pub fn load() -> Self {
        let var = |name: &str| std::env::var(format!("SUBTITLES_TEST_{name}")).ok();
        let millis = |name: &str| var(name)?.parse().ok().map(Duration::from_millis);
        let mut s = Self::production();
        if let Some(url) = var("API_URL") {
            s.api_url = url;
        }
        if let Some(url) = var("STREMIO_URL") {
            s.stremio_url = url;
        }
        if let Some(hosts) = var("ALLOWED_HOSTS") {
            s.allowed_hosts = Some(hosts.split(',').map(str::to_owned).collect());
        }
        s.allow_http = var("ALLOW_HTTP").as_deref() == Some("1");
        s.aligner = var("ALIGNER").map(PathBuf::from);
        s.timeout = millis("TIMEOUT_MS").unwrap_or(s.timeout);
        s.deadline = millis("DEADLINE_MS").unwrap_or(s.deadline);
        s.align_timeout = millis("ALIGN_TIMEOUT_MS").unwrap_or(s.align_timeout);
        s.pass_limit = millis("PASS_TIMEOUT_MS").unwrap_or(s.pass_limit);
        s.max_response = var("MAX_RESPONSE_BYTES").and_then(|v| v.parse().ok());
        s.clock = var("CLOCK").map(PathBuf::from);
        s
    }

    /// Hora actual en segundos Unix.
    pub fn now(&self) -> f64 {
        #[cfg(feature = "test-hooks")]
        if let Some(clock) = &self.clock {
            let text = std::fs::read_to_string(clock).unwrap_or_default();
            return text.trim().parse().unwrap_or(0.0);
        }
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_or(0.0, |d| d.as_secs_f64())
    }

    pub fn sleep(&self, time: Duration) {
        #[cfg(feature = "test-hooks")]
        if let Some(clock) = &self.clock {
            let later = self.now() + time.as_secs_f64();
            let new = clock.with_extension("espera");
            if std::fs::write(&new, format!("{later}\n")).is_ok() {
                let _ = std::fs::rename(new, clock);
            }
            return;
        }
        std::thread::sleep(time);
    }
}
