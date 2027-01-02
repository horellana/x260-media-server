//! Crea en Jellyfin la cuenta sin privilegios de `run` y la clave de API de `clean`.

use std::ffi::OsString;
use std::fs::File;
use std::io::{self, BufRead, IsTerminal, Read};

use base64::prelude::{Engine, BASE64_URL_SAFE_NO_PAD};
use rustix::termios::{tcgetattr, tcsetattr, LocalModes, OptionalActions};
use serde::Deserialize;
use serde_json::{json, Value};

use super::files::{read_json, write_atomic};
use super::hooks::Settings;
use super::http::{Http, Method};
use super::jellyfin::{local_url, Jellyfin};
use super::run::Account;
use super::{log, Options, Result};

const ACCOUNT: &str = "x260-subtitulos";
const KEY_NAME: &str = "x260-subtitles-clean";

/// Lee una línea de la entrada, sin mostrarla si es un terminal.
fn read_password() -> Result<String> {
    let stdin = io::stdin();
    let saved = stdin
        .is_terminal()
        .then(|| tcgetattr(&stdin).ok())
        .flatten();
    if let Some(saved) = &saved {
        log("contraseña de administrador de Jellyfin:");
        let mut silent = saved.clone();
        silent.local_modes -= LocalModes::ECHO;
        tcsetattr(&stdin, OptionalActions::Flush, &silent)
            .map_err(|_| "no se puede ocultar la contraseña")?;
    }
    let mut line = String::new();
    let read = stdin.lock().take(4096).read_line(&mut line);
    if let Some(saved) = &saved {
        let _ = tcsetattr(&stdin, OptionalActions::Now, saved);
    }
    read.map_err(|_| "no se puede leer la contraseña")?;
    Ok(line.trim_end_matches(['\r', '\n']).to_owned())
}

fn random_password() -> Result<String> {
    let mut bytes = [0; 24];
    File::open("/dev/urandom")
        .and_then(|mut f| f.read_exact(&mut bytes))
        .map_err(|_| "no se puede generar una contraseña")?;
    Ok(BASE64_URL_SAFE_NO_PAD.encode(bytes))
}

pub fn command(arguments: Vec<OsString>) -> Result<bool> {
    let options = Options::parse(
        arguments,
        &[
            "--jellyfin-url",
            "--account-file",
            "--admin-key-file",
            "--admin-user",
        ],
    )?;
    let url = local_url(&options.text("--jellyfin-url")?)?;
    let account_file = options.path("--account-file")?;
    let key_file = options.path("--admin-key-file")?;
    let admin = options.text("--admin-user")?;
    let password = read_password()?;

    let settings = Settings::load();
    let http = Http::new(&settings);
    let mut jellyfin = Jellyfin::new(&http, url, "jellyfin-subtitles-register");
    let user = jellyfin.login(&admin, &password)?;
    let result = if user["Policy"]["IsAdministrator"] == true {
        account(&jellyfin, &account_file).and_then(|()| key(&jellyfin, &key_file))
    } else {
        Err("ese usuario no es administrador".to_owned())
    };
    // La sesión de administrador no debe seguir viva.
    jellyfin.logout();
    result.map(|()| true)
}

fn account(jellyfin: &Jellyfin, file: &std::path::Path) -> Result<()> {
    let users: Vec<Value> = jellyfin.get("/Users")?;
    let saved = read_json::<Account>(file)
        .ok()
        .filter(|a| a.username == ACCOUNT);
    let user = match users.into_iter().find(|u| u["Name"] == ACCOUNT) {
        Some(user) => {
            if saved.is_none() {
                return Err(format!(
                    "la cuenta {ACCOUNT} ya existe y falta su contraseña en {}: borrarla en Jellyfin y repetir",
                    file.display()
                ));
            }
            user
        }
        None => {
            let password = match saved {
                Some(account) => account.password,
                None => random_password()?,
            };
            // Primero el archivo: si algo falla después, la contraseña no se pierde.
            let account = json!({"username": ACCOUNT, "password": password});
            write_atomic(file, account.to_string().as_bytes())?;
            let body = json!({"Name": ACCOUNT, "Password": password});
            jellyfin
                .request(Method::Post, "/Users/New", Some(&body))?
                .json()
                .ok_or("respuesta inesperada de Jellyfin")?
        }
    };
    let mut policy = user["Policy"].clone();
    let Some(values) = policy.as_object_mut() else {
        return Err("respuesta inesperada de Jellyfin".into());
    };
    // Solo lo que necesita: ver las bibliotecas y gestionar subtítulos.
    for (name, value) in [
        ("IsAdministrator", false),
        ("IsHidden", true),
        ("EnableSubtitleManagement", true),
        ("EnableAllFolders", true),
        ("EnableContentDeletion", false),
        ("EnableContentDownloading", false),
        ("EnableRemoteAccess", false),
        ("EnableRemoteControlOfOtherUsers", false),
        ("EnableLiveTvAccess", false),
        ("EnableLiveTvManagement", false),
        ("EnablePublicSharing", false),
    ] {
        values.insert(name.to_owned(), Value::Bool(value));
    }
    let id = user["Id"]
        .as_str()
        .filter(|id| id.bytes().all(|b| b.is_ascii_hexdigit() || b == b'-'))
        .ok_or("respuesta inesperada de Jellyfin")?;
    jellyfin.request(Method::Post, &format!("/Users/{id}/Policy"), Some(&policy))?;
    Ok(())
}

fn key(jellyfin: &Jellyfin, file: &std::path::Path) -> Result<()> {
    #[derive(Deserialize)]
    #[serde(rename_all = "PascalCase")]
    struct Key {
        access_token: String,
        app_name: Option<String>,
    }
    #[derive(Deserialize)]
    #[serde(rename_all = "PascalCase")]
    struct Keys {
        items: Vec<Key>,
    }
    let find = || -> Result<Option<String>> {
        let keys: Keys = jellyfin.get("/Auth/Keys")?;
        Ok(keys
            .items
            .into_iter()
            .find(|k| k.app_name.as_deref() == Some(KEY_NAME))
            .map(|k| k.access_token))
    };
    let mut key = find()?;
    if key.is_none() {
        jellyfin.request(Method::Post, &format!("/Auth/Keys?app={KEY_NAME}"), None)?;
        key = find()?;
    }
    let key = key.ok_or("Jellyfin no ha creado la clave")?;
    write_atomic(file, format!("{key}\n").as_bytes())
}
