//! Lectura y escritura de SRT. La entrada viene de Internet: tamaño, número de líneas y
//! tiempos están acotados.

/// Los SRT reales no llegan a 1 MB.
pub const MAX_BYTES: u64 = 4 * 1024 * 1024;
const MAX_CUES: usize = 20_000;
const MAX_HOURS: i64 = 23;

#[derive(Debug)]
pub struct Cue {
    /// Milisegundos.
    pub start: i64,
    pub end: i64,
    /// Líneas separadas por "\n", sin líneas en blanco.
    pub text: String,
}

/// Devuelve las líneas ordenadas por su inicio. Un archivo vacío no tiene ninguna.
pub fn parse(data: &[u8]) -> Result<Vec<Cue>, String> {
    if data.len() as u64 > MAX_BYTES {
        return Err("subtítulo demasiado grande".into());
    }
    let text = decode(data)?;
    let lines: Vec<&str> = text.lines().collect();
    let mut timings = Vec::new();
    for (at, line) in lines.iter().enumerate() {
        if let Some(times) = timing(line)? {
            if timings.len() == MAX_CUES {
                return Err("demasiadas líneas de subtítulo".into());
            }
            timings.push((at, times));
        }
    }
    if timings.is_empty() {
        return match text.trim() {
            "" => Ok(Vec::new()),
            _ => Err("no hay ningún tiempo de SRT".into()),
        };
    }

    let mut cues = Vec::with_capacity(timings.len());
    let mut inverted = 0;
    for (i, &(at, (start, end))) in timings.iter().enumerate() {
        let next = timings.get(i + 1).map(|t| t.0);
        let mut body: Vec<&str> = lines[at + 1..next.unwrap_or(lines.len())].to_vec();
        while body.last().is_some_and(|l| l.trim().is_empty()) {
            body.pop();
        }
        // La última línea puede ser el número de la siguiente.
        if next.is_some() {
            if let Some(last) = body.last() {
                let number = last.trim().parse::<usize>().ok();
                let apart = body.len() > 1 && body[body.len() - 2].trim().is_empty();
                if number.is_some() && (apart || number == Some(i + 2)) {
                    body.pop();
                }
            }
        }
        body.retain(|l| !l.trim().is_empty());
        // Algún fin mal puesto se tolera; muchos delatan un archivo roto.
        if end <= start {
            inverted += 1;
        }
        cues.push(Cue {
            start,
            end: end.max(start + 1),
            text: body.join("\n"),
        });
    }
    if inverted * 20 > cues.len() {
        return Err("demasiadas líneas que acaban antes de empezar".into());
    }
    cues.sort_by_key(|c| c.start);
    Ok(cues)
}

/// UTF-8 (con o sin BOM) y, si no lo es, CP1252, lo habitual en subtítulos en español.
fn decode(data: &[u8]) -> Result<String, String> {
    let data = data.strip_prefix(b"\xef\xbb\xbf").unwrap_or(data);
    // Un ZIP, una imagen o UTF-16 llevan bytes nulos o de control; un SRT, no.
    if data
        .iter()
        .any(|&b| b < 0x20 && !matches!(b, b'\t' | b'\n' | b'\r' | 0x0c))
    {
        return Err("no es un archivo de texto".into());
    }
    let text = match std::str::from_utf8(data) {
        Ok(text) => text.to_owned(),
        Err(_) => data.iter().map(|&b| cp1252(b)).collect(),
    };
    // Finales de línea de Windows, y de Mac antiguo.
    Ok(text.replace("\r\n", "\n").replace('\r', "\n"))
}

fn cp1252(byte: u8) -> char {
    // 0x80-0x9F es lo único que difiere de Latin-1.
    const HIGH: &str = "€\u{81}‚ƒ„…†‡ˆ‰Š‹Œ\u{8d}Ž\u{8f}\u{90}‘’“”•–—˜™š›œ\u{9d}žŸ";
    match byte {
        0x80..=0x9f => HIGH.chars().nth(usize::from(byte - 0x80)).unwrap_or('?'),
        _ => char::from(byte),
    }
}

/// `Ok(None)` si la línea no es de tiempos; error si lo parece pero son imposibles.
fn timing(line: &str) -> Result<Option<(i64, i64)>, String> {
    let Some((left, right)) = line.split_once("-->") else {
        return Ok(None);
    };
    let left = left.trim();
    if !(left.starts_with(|c: char| c.is_ascii_digit()) && left.contains(':')) {
        return Ok(None);
    }
    // Tras el segundo tiempo puede haber coordenadas.
    let right = right.split_whitespace().next().unwrap_or("");
    match (stamp(left), stamp(right)) {
        (Some(start), Some(end)) => Ok(Some((start, end))),
        _ => Err("tiempos imposibles".into()),
    }
}

/// HH:MM:SS,mmm en milisegundos.
fn stamp(text: &str) -> Option<i64> {
    fn number(text: &str, digits: usize, max: i64) -> Option<i64> {
        let valid = (1..=digits).contains(&text.len()) && text.bytes().all(|b| b.is_ascii_digit());
        text.parse().ok().filter(|&n| valid && n <= max)
    }
    let (clock, fraction) = text.split_once([',', '.'])?;
    let mut parts = clock.split(':');
    let hours = number(parts.next()?, 2, MAX_HOURS)?;
    let minutes = number(parts.next()?, 2, 59)?;
    let seconds = number(parts.next()?, 2, 59)?;
    // ",5" son 500 ms.
    let millis = number(fraction, 3, 999)? * 10_i64.pow(3 - fraction.len() as u32);
    match parts.next() {
        None => Some(((hours * 60 + minutes) * 60 + seconds) * 1000 + millis),
        Some(_) => None,
    }
}

pub fn render(cues: &[Cue]) -> String {
    fn clock(ms: i64) -> String {
        format!(
            "{:02}:{:02}:{:02},{:03}",
            ms / 3_600_000,
            ms / 60_000 % 60,
            ms / 1000 % 60,
            ms % 1000
        )
    }
    cues.iter()
        .enumerate()
        .map(|(i, c)| {
            format!(
                "{}\n{} --> {}\n{}\n\n",
                i + 1,
                clock(c.start),
                clock(c.end),
                c.text
            )
        })
        .collect()
}
