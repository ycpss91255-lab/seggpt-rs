//! 單執行緒對照，沿用產品的取樣座標與量化順序。
use super::*;

const AREA: usize = SIDE * SIDE;
const MEAN: [f32; 3] = [0.485, 0.456, 0.406];
const STD: [f32; 3] = [0.229, 0.224, 0.225];

struct Tap {
    first: usize,
    second: usize,
    low: i32,
    high: i32,
}

fn taps(size: usize, horizontal: bool) -> impl Iterator<Item = Tap> {
    let scale = (SIDE as f64 / size as f64).recip();
    (0..SIDE).map(move |i| {
        let pos = ((i as f64 + 0.5) * scale - 0.5) as f32;
        let base = pos.floor() as isize;
        let clamp = |x: isize| x.clamp(0, size as isize - 1) as usize;
        let fraction = if horizontal && (base < 0 || base >= size as isize - 1) {
            0.0
        } else {
            pos - base as f32
        };
        Tap {
            first: clamp(base),
            second: clamp(base + 1),
            low: ((1.0 - fraction) * 2048.0).round_ties_even() as i32,
            high: (fraction * 2048.0).round_ties_even() as i32,
        }
    })
}

fn resize(image: &RgbImage, output: &mut [u8]) {
    let (width, height) = (image.width() as usize, image.height() as usize);
    let stride = width * 3;
    let src = image.as_raw();
    if width == SIDE * 2 && height == SIDE * 2 {
        for (rows, dst) in src
            .chunks_exact(2 * stride)
            .zip(output.chunks_exact_mut(3 * SIDE))
        {
            let (a, b) = rows.split_at(stride);
            for ((top, bottom), pixel) in a
                .chunks_exact(6)
                .zip(b.chunks_exact(6))
                .zip(dst.chunks_exact_mut(3))
            {
                for c in 0..3 {
                    let sum =
                        top[c] as u16 + top[c + 3] as u16 + bottom[c] as u16 + bottom[c + 3] as u16;
                    pixel[c] = ((sum + 2) >> 2) as u8;
                }
            }
        }
        return;
    }
    let columns: Vec<_> = taps(width, true).collect();
    let horizontal = |y: usize, row: &mut [i32]| {
        let src = &src[y * stride..(y + 1) * stride];
        for (pixel, x) in row.chunks_exact_mut(3).zip(&columns) {
            let a = &src[3 * x.first..][..3];
            let b = &src[3 * x.second..][..3];
            for c in 0..3 {
                pixel[c] = (a[c] as i32 * x.low + b[c] as i32 * x.high) >> 4;
            }
        }
    };
    let mut a = [0; SIDE * 3];
    let mut b = [0; SIDE * 3];
    let mut previous = (usize::MAX, usize::MAX);
    for (dst, y) in output.chunks_exact_mut(SIDE * 3).zip(taps(height, false)) {
        if previous.0 != y.first {
            if previous.1 == y.first {
                std::mem::swap(&mut a, &mut b);
                previous.1 = previous.0;
            } else {
                horizontal(y.first, &mut a);
            }
        }
        if previous.1 != y.second {
            horizontal(y.second, &mut b);
        }
        previous = (y.first, y.second);
        for i in 0..SIDE * 3 {
            dst[i] = ((((a[i] * y.low) >> 16) + ((b[i] * y.high) >> 16) + 2) >> 2) as u8;
        }
    }
}

pub(super) fn prepare(case: &Case) -> Prepared {
    let table: [[f32; 256]; 3] =
        std::array::from_fn(|c| std::array::from_fn(|v| (v as f32 / 255.0 - MEAN[c]) / STD[c]));
    let mut target = vec![0; AREA * 3];
    resize(&case.target, &mut target);
    let mut rgb = vec![0; AREA * 3];
    let mut binary = vec![0; AREA];
    let mut images = Vec::with_capacity(case.refs.len() * 6 * AREA);
    let mut labels = Vec::with_capacity(case.refs.len() * 6 * AREA);
    for (reference, mask) in &case.refs {
        resize(reference, &mut rgb);
        let nearest = |size: u32| {
            let scale = (SIDE as f64 / size as f64).recip();
            (0..SIDE).map(move |i| ((i as f64 * scale) as usize).min(size as usize - 1))
        };
        let cols: Vec<_> = nearest(mask.width()).collect();
        for (row, y) in binary.chunks_exact_mut(SIDE).zip(nearest(mask.height())) {
            let src = &mask.as_raw()[y * mask.width() as usize..];
            for (v, &x) in row.iter_mut().zip(&cols) {
                *v = u8::from(src[x] != 0) * 255;
            }
        }
        for (c, lut) in table.iter().enumerate() {
            images.extend(rgb.chunks_exact(3).map(|p| lut[p[c] as usize]));
            images.extend(target.chunks_exact(3).map(|p| lut[p[c] as usize]));
            labels.extend(binary.iter().map(|&v| lut[v as usize]));
            labels.resize(labels.len() + AREA, lut[0]);
        }
    }
    Prepared {
        target,
        refs: Vec::new(),
        masks: Vec::new(),
        images,
        labels,
    }
}

pub(super) fn finish(pred: &[f32], width: usize, height: usize) -> Vec<u8> {
    let mut mask = vec![0u16; AREA];
    for (c, plane) in pred.chunks_exact(AREA).enumerate() {
        for (sum, &v) in mask.iter_mut().zip(plane) {
            *sum += ((v * STD[c] + MEAN[c]) * 255.0) as u8 as u16;
        }
    }
    let mask: Vec<_> = mask.into_iter().map(|v| u8::from(v > 255) * 255).collect();
    let nearest = |size: usize| {
        let scale = SIDE as f32 / size as f32;
        (0..size).map(move |i| ((i as f32 * scale) as usize).min(SIDE - 1))
    };
    let cols: Vec<_> = nearest(width).collect();
    let mut result = Vec::with_capacity(width * height);
    for y in nearest(height) {
        let row = &mask[y * SIDE..];
        result.extend(cols.iter().map(|&x| row[x]));
    }
    result
}
pub(super) fn identical(a: &Prepared, b: &Prepared) -> bool {
    let bits = |x: &f32| x.to_bits();
    a.images.iter().map(bits).eq(b.images.iter().map(bits))
        && a.labels.iter().map(bits).eq(b.labels.iter().map(bits))
}
#[cfg(test)]
mod tests {
    use super::*;

    fn bytes() -> impl Iterator<Item = u8> {
        let mut seed = 48u32;
        std::iter::from_fn(move || {
            seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
            Some((seed >> 24) as u8)
        })
    }

    #[test]
    fn inputs_match() {
        let mut random = bytes();
        for n in [1, 8] {
            let refs = [
                (1, 1),
                (896, 896),
                (1013, 711),
                (321, 233),
                (448, 448),
                (1, 503),
                (915, 1),
                (64, 777),
            ]
            .into_iter()
            .take(n)
            .map(|(w, h)| {
                let image = RgbImage::from_fn(w, h, |_, _| {
                    image::Rgb(std::array::from_fn(|_| random.next().unwrap()))
                });
                let mask =
                    GrayImage::from_fn(w, h, |_, _| image::Luma([random.next().unwrap() & 1]));
                (image, mask)
            })
            .collect();
            let case = Case {
                id: String::new(),
                target: RgbImage::from_fn(317, 569, |_, _| {
                    image::Rgb(std::array::from_fn(|_| random.next().unwrap()))
                }),
                refs,
            };
            let baseline = Prepared::new(&case);
            let actual = prepare(&case);
            assert!(identical(&baseline, &actual));
        }
    }

    #[test]
    fn masks_match() {
        let pred: Vec<_> = bytes()
            .take(3 * SIDE * SIDE)
            .map(|x| x as f32 / 32.0 - 4.0)
            .collect();
        for (w, h) in [(713, 955), (896, 896), (113, 171), (1, 1), (448, 448)] {
            assert!(finish(&pred, w, h) == postprocess(&pred, SIDE, SIDE, w, h));
        }
    }
}
