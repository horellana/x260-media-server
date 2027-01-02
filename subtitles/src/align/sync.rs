//! Alineación: qué velocidad y qué desfases hacen coincidir las líneas con la voz, y si el
//! resultado es de fiar.
//!
//! Se correlaciona la señal de voz con "hay subtítulo / no lo hay". Como cada línea es un
//! intervalo, basta con sumas acumuladas de la señal y no hace falta FFT. Para decidir si
//! es de fiar se mira cada línea por separado y se exige que no haya ningún tramo sin apoyo.

use super::audio::FRAME;
use std::collections::VecDeque;

/// Umbrales para dar un resultado por bueno. Dar por bueno uno malo es el peor error.
///
/// Salen de 8 títulos reales (películas y episodios) con sus subtítulos incrustados en
/// español e inglés, 13 pistas: 91 casos bien alineados (original, +7,3 s, -45 s, de 25 a
/// 23,976, cortes y un hueco sin líneas), 39 subtítulos de otro título y 104 mezclas (un
/// cuarto o la mitad de otro título, un salto o un tramo de 60 s). Cada umbral queda en el
/// hueco entre los grupos. Siguen siendo PROVISIONALES: son pocos títulos.
mod threshold {
    /// Apoyo medio de las líneas (ver `Speech::profile`). Bien alineados: 0,36 o más; de
    /// otro título: 0,09 o menos.
    pub const MIN_SUPPORT: f64 = 0.18;
    /// Evidencia conjunta: apoyo medio por la raíz del número de líneas. Bien alineados:
    /// 10 o más; de otro título: 2,7 o menos.
    pub const MIN_EVIDENCE: f64 = 5.0;
    /// Líneas seguidas en las que se busca un tramo sin apoyo: unos 3 o 4 minutos de
    /// diálogo. La música y los silencios no cuentan: sin líneas no hay nada que apoyar.
    pub const STRETCH_LINES: usize = 60;
    /// Apoyo del peor tramo respecto al medio. Bien alineados: 0,14 o más; mezclas: -0,03
    /// o menos.
    pub const MIN_STRETCH: f64 = 0.06;
    /// Tramos más cortos en los que se busca que la voz señale claramente a otro sitio.
    pub const CONTRADICTION_LINES: usize = 40;
    /// Cuánto puede superar, en desviaciones típicas, otro desplazamiento de un tramo al de
    /// donde está. Bien alineados: 4,0 como mucho; mezclas: casi todas, más de 4,3.
    pub const MAX_CONTRADICTION: f64 = 4.5;
    /// Con menos líneas no se puede juzgar.
    pub const MIN_LINES: usize = 100;
    /// Fracción de la duración entre la primera línea y la última.
    pub const MIN_COVERAGE: f64 = 0.7;
    /// Desfase máximo creíble, en segundos.
    pub const MAX_SHIFT: f64 = 300.0;
}

/// Margen de búsqueda global, mayor que el desfase admitido: así uno excesivo se ve y se
/// rechaza en vez de confundirse con un pico casual.
const SEARCH: f64 = 330.0;
const NTSC: f64 = 24000.0 / 1001.0;
/// Cambios de velocidad entre 23,976, 24 y 25 fotogramas por segundo.
const RATIOS: [f64; 7] = [
    1.0,
    25.0 / NTSC,
    NTSC / 25.0,
    25.0 / 24.0,
    24.0 / 25.0,
    24.0 / NTSC,
    NTSC / 24.0,
];
/// Ventanas locales, para los cortes: 4 minutos cada minuto, en tramos.
const WINDOW: i64 = 240 * 20;
const STEP: i64 = 60 * 20;
/// Cuánto puede apartarse el desfase de una ventana del global, en tramos (40 s).
const LOCAL_SEARCH: i64 = 40 * 20;
/// Fracción de una ventana con subtítulo necesaria para evaluarla.
const MIN_WINDOW_CONTENT: f64 = 0.1;
/// Desplazamientos con los que se compara cada línea: hasta 90 s cada medio segundo. Los 2 s
/// de alrededor de donde está no cuentan como "otro sitio".
const SUPPORT_RANGE: i64 = 90 * 20;
const SUPPORT_STEP: i64 = 10;
/// Posición del desplazamiento cero en un perfil.
const HERE: usize = (SUPPORT_RANGE / SUPPORT_STEP) as usize;
/// Suelo de la dispersión, para que un tramo plano no infle el apoyo.
const MIN_SPREAD: f64 = 0.05;
/// Dos desfases a menos de esto (segundos) son el mismo.
const SAME: f64 = 0.4;
/// Lo que cuesta cambiar de desfase entre dos líneas, en unidades de señal por tramo: unas
/// diez líneas bien encajadas. Con menos, el desfase salta de una línea a otra por azar.
const SWITCH_COST: f64 = 300.0;
/// Cuánto debe superar el pico de una ventana al siguiente (a más de 2 s) para fiarse de él
/// al buscar cortes. Con audio de otro sitio todos los picos se parecen.
const PROMINENCE: f64 = 1.6;
const PEAK_WIDTH: i64 = 2 * 20;
/// Un desfase menor que esto está dentro del error del método: no se toca.
const NEGLIGIBLE: f64 = 0.2;

pub struct Verdict {
    pub confident: bool,
    pub score: f64,
    /// Apoyo del peor tramo de líneas respecto al medio, entre 0 y 1.
    pub agree: f64,
    /// Cuántas desviaciones típicas se aparta del azar el conjunto de las líneas.
    pub evidence: f64,
    /// Cuánto señala a otro sitio el tramo que más lo hace, en desviaciones típicas.
    pub contradiction: f64,
    pub coverage: f64,
    /// Tiempos propuestos (segundos) para cada línea; solo valen si `confident`.
    pub times: Vec<(f64, f64)>,
}

/// La señal de voz con sus sumas acumuladas.
struct Speech {
    sums: Vec<f64>,
    energy: f64,
}

impl Speech {
    fn new(signal: &[f32]) -> Speech {
        let mean = signal.iter().map(|&v| f64::from(v)).sum::<f64>() / signal.len().max(1) as f64;
        let mut sums = Vec::with_capacity(signal.len() + 1);
        let (mut total, mut energy) = (0.0, 0.0);
        sums.push(0.0);
        for &v in signal {
            let v = f64::from(v) - mean;
            total += v;
            energy += v * v;
            sums.push(total);
        }
        Speech { sums, energy }
    }

    fn len(&self) -> i64 {
        self.sums.len() as i64 - 1
    }

    /// Suma de la señal y número de tramos de [start, end) que caen dentro del audio.
    fn over(&self, start: i64, end: i64) -> (f64, i64) {
        let (a, b) = (start.clamp(0, self.len()), end.clamp(0, self.len()));
        (self.sums[b as usize] - self.sums[a as usize], b - a)
    }

    /// Suma y tramos cubiertos por unos intervalos desplazados `lag` tramos.
    fn overlap(&self, spans: &[(i64, i64)], lag: i64) -> (f64, i64) {
        spans.iter().fold((0.0, 0), |(sum, count), &(a, b)| {
            let (s, n) = self.over(a + lag, b + lag);
            (sum + s, count + n)
        })
    }

    /// Lo que divide la suma de la señal para convertirla en correlación.
    fn scale(&self, spans: &[(i64, i64)]) -> f64 {
        let (_, count) = self.overlap(spans, 0);
        let variance = count as f64 * (1.0 - count as f64 / self.len().max(1) as f64);
        (self.energy * variance.max(0.0)).sqrt()
    }

    /// Señal media bajo una línea en cada desplazamiento de alrededor.
    fn profile(&self, (start, end): (f64, f64)) -> Vec<f64> {
        let (start, end) = (frame(start), frame(end));
        (-SUPPORT_RANGE..=SUPPORT_RANGE)
            .step_by(SUPPORT_STEP as usize)
            .map(|lag| {
                let (sum, count) = self.over(start + lag, end + lag);
                sum / count.max(1) as f64
            })
            .collect()
    }

    /// Correlación de Pearson entre la señal y la máscara de los intervalos.
    fn correlation(&self, spans: &[(i64, i64)], lag: i64) -> f64 {
        let (sum, count) = self.overlap(spans, lag);
        let variance = count as f64 * (1.0 - count as f64 / self.len().max(1) as f64);
        // Con menos de 10 s dentro del audio no hay nada que medir.
        if count < 200 || variance <= 0.0 || self.energy <= 1e-9 {
            return 0.0;
        }
        sum / (self.energy * variance).sqrt()
    }
}

/// Intervalos en tramos, sin solapes. Las líneas llegan ordenadas por su inicio.
fn spans(times: impl Iterator<Item = (f64, f64)>) -> Vec<(i64, i64)> {
    let mut spans: Vec<(i64, i64)> = Vec::new();
    for (start, end) in times {
        let (a, b) = (frame(start), frame(end));
        match spans.last_mut() {
            Some(last) if a <= last.1 => last.1 = last.1.max(b),
            _ => spans.push((a, b)),
        }
    }
    spans
}

fn frame(seconds: f64) -> i64 {
    (seconds / FRAME).round() as i64
}

/// Mejor desplazamiento en [-range, range], afinado entre tramos con una parábola.
fn peak(range: i64, value: impl Fn(i64) -> f64) -> (f64, f64) {
    let (mut best, mut top) = (0, f64::NEG_INFINITY);
    for lag in -range..=range {
        let v = value(lag);
        if v > top {
            (best, top) = (lag, v);
        }
    }
    let (before, after) = (value(best - 1), value(best + 1));
    let curve = before - 2.0 * top + after;
    let fraction = if curve < 0.0 {
        (0.5 * (before - after) / curve).clamp(-0.5, 0.5)
    } else {
        0.0
    };
    (best as f64 + fraction, top)
}

struct Window {
    /// Desfase propio respecto al global, en segundos; `None` si el pico está en el borde.
    offset: Option<f64>,
    /// El pico destaca sobre los demás.
    clear: bool,
}

/// `times` son los inicios y finales en segundos, ordenados por inicio.
pub fn align(signal: &[f32], times: &[(f64, f64)]) -> Verdict {
    let mut verdict = Verdict {
        confident: false,
        score: 0.0,
        agree: 0.0,
        evidence: 0.0,
        contradiction: 0.0,
        coverage: 0.0,
        times: times.to_vec(),
    };
    let speech = Speech::new(signal);
    if times.is_empty() || speech.energy <= 1e-9 {
        return verdict;
    }

    // Cada velocidad se ajusta entera, cortes incluidos, y gana la que mejor acaba: con un
    // solo desfase global, un subtítulo con cortes puede parecerse más a otra velocidad.
    let mut top = f64::NEG_INFINITY;
    for ratio in RATIOS {
        let (merit, candidate) = fit(&speech, times, ratio);
        if merit > top {
            (top, verdict) = (merit, candidate);
        }
    }
    verdict
}

/// Ajusta las líneas suponiendo un cambio de velocidad. Devuelve también su mérito para
/// comparar velocidades: la correlación menos lo que cuestan sus cambios de desfase, porque
/// una velocidad equivocada imita la buena a base de escalones.
fn fit(speech: &Speech, times: &[(f64, f64)], ratio: f64) -> (f64, Verdict) {
    let scaled: Vec<(f64, f64)> = times.iter().map(|&(a, b)| (a * ratio, b * ratio)).collect();
    let mask = spans(scaled.iter().copied());
    let (lag, _) = peak(frame(SEARCH), |lag| speech.correlation(&mask, lag));
    let shift = lag * FRAME;
    let global: Vec<(f64, f64)> = scaled
        .iter()
        .map(|&(a, b)| (a + shift, b + shift))
        .collect();

    let windows = local_offsets(speech, &global);
    let offsets = assign(speech, &global, &plateaus(&windows));
    let mut moved: Vec<(f64, f64)> = global
        .iter()
        .zip(&offsets)
        .map(|(&(a, b), &offset)| (a + offset, b + offset))
        .collect();
    // No mover lo que ya está bien.
    for (new, &old) in moved.iter_mut().zip(times) {
        if (new.0 - old.0).abs() < NEGLIGIBLE && (new.1 - old.1).abs() < NEGLIGIBLE {
            *new = old;
        }
    }

    // Al cambiar de desfase dos líneas pueden cruzarse, y lo que sigue las quiere en orden.
    let mut sorted = moved.clone();
    sorted.sort_by(|a, b| a.0.total_cmp(&b.0));

    let placed = spans(sorted.iter().copied());
    let score = speech.correlation(&placed, 0);
    let switches = offsets.windows(2).filter(|w| w[0] != w[1]).count();
    let merit = score - switches as f64 * SWITCH_COST / speech.scale(&placed).max(1.0);
    let duration = speech.len() as f64 * FRAME;
    let first = sorted.first().map_or(0.0, |t| t.0);
    let last = moved.iter().fold(0.0, |m: f64, t| m.max(t.1));
    let coverage = ((last.min(duration) - first.max(0.0)) / duration).clamp(0.0, 1.0);

    let support = judge(speech, &sorted);
    let evidence = support.mean * (sorted.len() as f64).sqrt();

    let within_reach = offsets
        .iter()
        .all(|offset| (shift + offset).abs() <= threshold::MAX_SHIFT);
    let verdict = Verdict {
        confident: within_reach
            && sorted.len() >= threshold::MIN_LINES
            && support.mean >= threshold::MIN_SUPPORT
            && evidence >= threshold::MIN_EVIDENCE
            && support.weakest >= threshold::MIN_STRETCH
            && support.contradiction <= threshold::MAX_CONTRADICTION
            && coverage >= threshold::MIN_COVERAGE,
        score,
        agree: support.weakest,
        evidence,
        contradiction: support.contradiction,
        coverage,
        times: moved,
    };
    (merit, verdict)
}

/// Compara un perfil con los desplazamientos de otro sitio: cuántas desviaciones típicas
/// destaca donde está, y cuántas le saca el mejor de los otros.
fn compare(profile: &[f64], min_spread: f64) -> (f64, f64) {
    let elsewhere = profile.iter().enumerate().filter_map(|(i, &value)| {
        let far = i.abs_diff(HERE) as i64 * SUPPORT_STEP > PEAK_WIDTH;
        far.then_some(value)
    });
    let (mut count, mut total, mut squares, mut best) = (0.0, 0.0, 0.0, f64::NEG_INFINITY);
    for value in elsewhere {
        count += 1.0;
        total += value;
        squares += value * value;
        best = f64::max(best, value);
    }
    let mean = total / count;
    let spread = (squares / count - mean * mean)
        .max(0.0)
        .sqrt()
        .max(min_spread);
    (
        (profile[HERE] - mean) / spread,
        (best - profile[HERE]) / spread,
    )
}

struct Judgement {
    /// Apoyo medio de las líneas.
    mean: f64,
    /// Apoyo del peor tramo respecto al medio, entre 0 y 1.
    weakest: f64,
    /// Lo más que señala un tramo a otro sitio.
    contradiction: f64,
}

/// Mira cada línea frente a su propio entorno, así que vale igual en un tramo de diálogo que
/// en uno lleno de música: cuánto se parece a voz lo que tiene debajo, comparado con lo que
/// tendría desplazada.
fn judge(speech: &Speech, lines: &[(f64, f64)]) -> Judgement {
    let width = threshold::CONTRADICTION_LINES.min(lines.len());
    let mut support = Vec::with_capacity(lines.len());
    // Los perfiles del tramo actual y su suma: juntos pesan mucho más que línea a línea.
    let mut recent: VecDeque<Vec<f64>> = VecDeque::with_capacity(width + 1);
    let mut sum = vec![0.0; 2 * HERE + 1];
    let mut contradiction = 0.0_f64;
    for &line in lines {
        let profile = speech.profile(line);
        support.push(compare(&profile, MIN_SPREAD).0);
        sum.iter_mut().zip(&profile).for_each(|(s, v)| *s += v);
        recent.push_back(profile);
        if recent.len() > width {
            if let Some(old) = recent.pop_front() {
                sum.iter_mut().zip(&old).for_each(|(s, v)| *s -= v);
            }
        }
        if recent.len() == width {
            // La escala de la suma no altera la comparación.
            contradiction = contradiction.max(compare(&sum, f64::MIN_POSITIVE).1);
        }
    }

    let mean = support.iter().sum::<f64>() / support.len().max(1) as f64;
    let stretch = threshold::STRETCH_LINES.min(support.len()).max(1);
    let weakest = support
        .windows(stretch)
        .map(|s| s.iter().sum::<f64>() / stretch as f64)
        .fold(f64::INFINITY, f64::min);
    Judgement {
        mean,
        weakest: if mean > 0.0 {
            (weakest / mean).clamp(0.0, 1.0)
        } else {
            0.0
        },
        contradiction,
    }
}

/// Desfase de cada ventana con subtítulos suficientes.
fn local_offsets(speech: &Speech, times: &[(f64, f64)]) -> Vec<Window> {
    let mut windows = Vec::new();
    let mut start = 0;
    while start + WINDOW <= speech.len() {
        // Las líneas están ordenadas por inicio.
        let from = times.partition_point(|t| frame(t.0) < start);
        let to = times.partition_point(|t| frame(t.0) < start + WINDOW);
        let inside = spans(times[from..to].iter().copied());
        let content: i64 = inside.iter().map(|&(a, b)| b - a).sum();
        if content as f64 >= MIN_WINDOW_CONTENT * WINDOW as f64 {
            let value = |lag| {
                let (sum, count) = speech.overlap(&inside, lag);
                // Normalizado: al final del vídeo parte de las líneas se sale del audio.
                sum / (count.max(1) as f64).sqrt()
            };
            let (lag, top) = peak(LOCAL_SEARCH, value);
            let second = (-LOCAL_SEARCH..=LOCAL_SEARCH)
                .filter(|&other| (other as f64 - lag).abs() > PEAK_WIDTH as f64)
                .map(value)
                .fold(0.0, f64::max);
            windows.push(Window {
                offset: (lag.abs() < LOCAL_SEARCH as f64 - 1.0).then_some(lag * FRAME),
                clear: top > PROMINENCE * second,
            });
        }
        start += STEP;
    }
    windows
}

/// Desfases claros que comparten varias ventanas cercanas: los candidatos a tramo entre cortes.
fn plateaus(windows: &[Window]) -> Vec<f64> {
    let mut stable: Vec<f64> = Vec::new();
    for (i, window) in windows.iter().enumerate() {
        let Some(own) = window.offset.filter(|_| window.clear) else {
            continue;
        };
        let near = &windows[i.saturating_sub(2)..(i + 3).min(windows.len())];
        let support = near
            .iter()
            .filter(|w| w.clear && w.offset.is_some_and(|o| (o - own).abs() <= SAME))
            .count();
        if support >= 2 {
            stable.push(own);
        }
    }
    stable.sort_by(f64::total_cmp);
    // Un grupo por desfase distinto; su mediana lo representa.
    let mut groups: Vec<Vec<f64>> = Vec::new();
    for value in stable {
        match groups.last_mut() {
            Some(group) if value - group[0] <= SAME => group.push(value),
            _ => groups.push(vec![value]),
        }
    }
    // Más cortes que estos no son creíbles.
    groups.sort_by_key(|g| std::cmp::Reverse(g.len()));
    groups.truncate(8);
    if groups.is_empty() {
        return vec![0.0];
    }
    groups.iter().map(|g| g[g.len() / 2]).collect()
}

/// Reparte los desfases entre las líneas (programación dinámica): cada línea prefiere el que
/// la pone sobre voz, y cambiar de uno a otro cuesta. Así el corte cae en su línea exacta y
/// no con la resolución de las ventanas.
fn assign(speech: &Speech, times: &[(f64, f64)], levels: &[f64]) -> Vec<f64> {
    let mut total = vec![0.0_f64; levels.len()];
    let mut came_from = Vec::with_capacity(times.len() * levels.len());
    for (line, &(start, end)) in times.iter().enumerate() {
        let best = (0..levels.len())
            .max_by(|&a, &b| total[a].total_cmp(&total[b]))
            .unwrap_or(0);
        let jump = total[best] - SWITCH_COST;
        for (level, &offset) in levels.iter().enumerate() {
            if line > 0 && jump > total[level] {
                total[level] = jump;
                came_from.push(best as u8);
            } else {
                came_from.push(level as u8);
            }
            let (sum, _) = speech.over(frame(start + offset), frame(end + offset));
            total[level] += sum;
        }
    }
    let mut level = (0..levels.len())
        .max_by(|&a, &b| total[a].total_cmp(&total[b]))
        .unwrap_or(0);
    let mut chosen = vec![0.0; times.len()];
    for line in (0..times.len()).rev() {
        chosen[line] = levels[level];
        level = usize::from(came_from[line * levels.len() + level]);
    }
    chosen
}
