pub(crate) fn palette(classes: usize) -> Vec<[u8; 3]> {
    let levels = ((classes - 1) as f64).powf(1.0 / 3.0) as usize + 1;
    let step = 256 / levels;
    let mut colors = Vec::with_capacity(levels.pow(3) + 1);
    for r in 0..levels {
        for g in 0..levels {
            for b in 0..levels {
                colors.push([r, g, b].map(|value| (255 - value * step) as u8));
            }
        }
    }
    if !colors.contains(&[0; 3]) {
        colors.push([0; 3]);
    }
    colors
}

fn by_area(masks: &[Vec<u8>]) -> Vec<usize> {
    let mut indices: Vec<_> = (0..masks.len()).collect();
    indices.sort_by_cached_key(|&index| masks[index].iter().filter(|&&value| value > 0).count());
    indices
}

pub(crate) fn instance_masks(masks: &[Vec<u8>], ids: &[i64], classes: usize) -> Vec<Vec<u8>> {
    let mut output = vec![vec![0; masks[0].len()]; classes];
    for index in by_area(masks) {
        if let Ok(id) = usize::try_from(ids[index]) {
            for (pixel, &value) in output[id].iter_mut().zip(&masks[index]) {
                if value > 0 {
                    *pixel = 255;
                }
            }
        }
    }
    output
}

pub(crate) fn semantic_colors(masks: &[Vec<u8>], ids: &[i64], colors: &[[u8; 3]]) -> Vec<[u8; 3]> {
    let mut output = vec![[0; 3]; masks[0].len()];
    for index in by_area(masks) {
        if let Ok(id) = usize::try_from(ids[index]) {
            for (pixel, &value) in output.iter_mut().zip(&masks[index]) {
                if value > 0 {
                    *pixel = colors[id];
                }
            }
        }
    }
    output
}

pub(crate) fn semantic_argmin(
    prediction: impl IntoIterator<Item = [u8; 3]>,
    colors: &[[u8; 3]],
    pixels: usize,
) -> Vec<bool> {
    let mut result = vec![false; colors.len() * pixels];
    for (index, pixel) in prediction.into_iter().enumerate() {
        let distance = |color: &[u8; 3]| {
            // NumPy 先以 uint8 相減，其 abs 仍保留溢位後的值。
            pixel
                .iter()
                .zip(color)
                .map(|(&a, &b)| u16::from(a.wrapping_sub(b)))
                .sum::<u16>()
        };
        let closest = colors
            .iter()
            .enumerate()
            .min_by_key(|(_, color)| distance(color))
            .unwrap()
            .0;
        result[closest * pixels + index] = true;
    }
    result
}

pub(crate) fn class_ids(
    counts: &[usize],
    supplied: Option<&[&[i64]]>,
) -> std::result::Result<(usize, Vec<Vec<i64>>), String> {
    if let Some(ids) = supplied {
        if ids.len() != counts.len()
            || !ids
                .iter()
                .zip(counts)
                .all(|(ids, &count)| ids.len() == count)
        {
            return Err("class_id 必須對應每張參考遮罩的通道數".into());
        }
        let max_id = ids
            .iter()
            .flat_map(|ids| ids.iter().copied())
            .max()
            .unwrap_or(-1);
        let classes = if max_id < 0 {
            0
        } else {
            usize::try_from(max_id)
                .ok()
                .and_then(|value| value.checked_add(1))
                .ok_or("class_id 超出可表示的類別數")?
        };
        return Ok((classes, ids.iter().map(|ids| ids.to_vec()).collect()));
    }
    let count = *counts.first().ok_or("至少需要一張參考遮罩")?;
    if counts.iter().any(|&other| other != count) {
        return Err(format!("各參考遮罩的通道數須一致：{counts:?}"));
    }
    let ids: Vec<_> = (0..count as i64).collect();
    Ok((count, vec![ids; counts.len()]))
}

/// RGB 影像可用 U8 或 [0, 1] 的 F32，遮罩也可用 Bool。
#[derive(Clone, Copy, Debug)]
pub enum Pixels<'a> {
    U8(&'a [u8]),
    F32(&'a [f32]),
    Bool(&'a [bool]),
}

/// 連續陣列，影像是 HWC，遮罩是 CHW 或 HW。
#[derive(Clone, Copy, Debug)]
pub struct Input<'a> {
    pub shape: &'a [usize],
    pub data: Pixels<'a>,
}

fn check_data(input: Input<'_>) -> std::result::Result<(), String> {
    let length = match input.data {
        Pixels::U8(values) => values.len(),
        Pixels::Bool(values) => values.len(),
        Pixels::F32(values) => {
            if values.iter().any(|value| !(0.0..=1.0).contains(value)) {
                return Err("F32 像素須在 [0, 1]".into());
            }
            values.len()
        }
    };
    let expected = input
        .shape
        .iter()
        .try_fold(1usize, |size, &dim| size.checked_mul(dim));
    if expected != Some(length) || length == 0 {
        return Err(format!(
            "陣列尺寸 {:?} 與資料長度 {length} 不符或為空",
            input.shape
        ));
    }
    Ok(())
}

pub(crate) fn image_dimensions(input: Input<'_>) -> std::result::Result<(usize, usize), String> {
    let &[height, width, 3] = input.shape else {
        return Err(format!("影像需為 (H, W, 3)，收到 {:?}", input.shape));
    };
    if matches!(input.data, Pixels::Bool(_)) {
        return Err("影像需為 U8 或 F32".into());
    }
    check_data(input)?;
    Ok((width, height))
}

pub(crate) fn mask_channels(
    input: Input<'_>,
    dimensions: (usize, usize),
) -> std::result::Result<usize, String> {
    let (channels, height, width) = match *input.shape {
        [height, width] => (1, height, width),
        [channels, height, width] => (channels, height, width),
        _ => {
            return Err(format!(
                "遮罩需為 (C, H, W) 或 (H, W)，收到 {:?}",
                input.shape
            ))
        }
    };
    if (width, height) != dimensions {
        return Err("參考影像與遮罩解析度不符".into());
    }
    check_data(input)?;
    Ok(channels)
}

pub(crate) fn to_bytes(data: Pixels<'_>) -> std::borrow::Cow<'_, [u8]> {
    match data {
        Pixels::U8(values) => std::borrow::Cow::Borrowed(values),
        Pixels::F32(values) => values
            .iter()
            .map(|value| (value * 255.0) as u8)
            .collect::<Vec<_>>()
            .into(),
        Pixels::Bool(values) => values
            .iter()
            .map(|&value| if value { 255 } else { 0 })
            .collect::<Vec<_>>()
            .into(),
    }
}

type PromptShape = ((usize, usize), usize);

pub(crate) fn validate_prompts(
    refs: &[Input<'_>],
    masks: &[Input<'_>],
) -> std::result::Result<Vec<PromptShape>, String> {
    if refs.len() != masks.len() {
        return Err(format!(
            "refs ({}) and masks ({}) length mismatch",
            refs.len(),
            masks.len()
        ));
    }
    if refs.is_empty() {
        return Err("至少需要一組 prompt".into());
    }
    refs.iter()
        .zip(masks)
        .map(|(&reference, &mask)| {
            let dimensions = image_dimensions(reference)?;
            Ok((dimensions, mask_channels(mask, dimensions)?))
        })
        .collect()
}

use crate::{denormalize, normalize_pairs, postprocess, resize_linear, resize_mask, MEAN, STD};
use std::{error::Error, time::Instant};

const SIDE: usize = 448;
type Result<T> = std::result::Result<T, Box<dyn Error + Send + Sync>>;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Mode {
    Instance,
    Semantic,
}

#[derive(Debug, serde::Serialize)]
pub struct Inference {
    /// 連續的 CHW 布林陣列。
    pub mask: Vec<bool>,
    pub shape: [usize; 3],
    pub class_id: Vec<i64>,
    pub inference_latency_ms: f64,
    /// ORT CUDA arena 在目前 session 生命期內的 MaxInUse（MiB）。
    /// 同模式與 N 的後續請求會共用該峰值。EPContext 或略過全部類別時回傳 0。
    pub gpu_mem_mb: f64,
}

pub(crate) fn infer_with(
    target: Input<'_>,
    refs: &[Input<'_>],
    masks: &[Input<'_>],
    mode: Mode,
    ids: Option<&[&[i64]]>,
    mut forward: impl FnMut(Mode, usize, &[f32], &[f32]) -> Result<(Vec<f32>, f64)>,
) -> Result<Inference> {
    let (width, height) = image_dimensions(target)?;
    let prompts = validate_prompts(refs, masks)?;
    let counts: Vec<_> = prompts.iter().map(|&(_, count)| count).collect();
    let (classes, ids) = class_ids(&counts, ids)?;
    let pixels = width * height;
    let len = classes.checked_mul(pixels).ok_or("輸出遮罩尺寸溢位")?;
    let mut result = Inference {
        mask: Vec::new(),
        shape: [classes, height, width],
        class_id: (0..classes).map(|id| id as i64).collect(),
        inference_latency_ms: 0.0,
        gpu_mem_mb: 0.0,
    };
    if classes == 0 {
        return Ok(result);
    }

    let target = resize_linear(&to_bytes(target.data), width, height, SIDE, SIDE);
    let start = Instant::now();
    let refs: Vec<_> = refs
        .iter()
        .zip(&prompts)
        .map(|(reference, &((w, h), _))| resize_linear(&to_bytes(reference.data), w, h, SIDE, SIDE))
        .collect();
    let masks: Vec<Vec<Vec<u8>>> = masks
        .iter()
        .zip(&prompts)
        .map(|(mask, &((w, h), _))| {
            to_bytes(mask.data)
                .chunks_exact(w * h)
                .map(|plane| resize_mask(plane, w, h, SIDE, SIDE))
                .collect()
        })
        .collect();
    let mut predict = |images: &[f32], labels: &[f32]| {
        let (raw, gpu_mem_mb) = forward(mode, refs.len(), images, labels)?;
        if raw.len() != 3 * SIDE * SIDE {
            return Err("ONNX pred 元素數不符".into());
        }
        result.gpu_mem_mb = result.gpu_mem_mb.max(gpu_mem_mb);
        Ok::<_, Box<dyn Error + Send + Sync>>(raw)
    };
    match mode {
        Mode::Instance => {
            result.mask.try_reserve_exact(len)?;
            let grouped: Vec<_> = masks
                .iter()
                .zip(&ids)
                .map(|(mask, ids)| instance_masks(mask, ids, classes))
                .collect();
            for id in 0..classes {
                let masks: Vec<_> = grouped.iter().map(|mask| mask[id].clone()).collect();
                let (images, labels) = normalize_pairs(&target, &refs, &masks);
                let raw = predict(&images, &labels)?;
                result.mask.extend(
                    postprocess(&raw, SIDE, SIDE, width, height)
                        .into_iter()
                        .map(|value| value != 0),
                );
            }
        }
        Mode::Semantic => {
            let colors = palette(classes);
            let masks: Vec<_> = masks
                .iter()
                .zip(&ids)
                .map(|(mask, ids)| semantic_colors(mask, ids, &colors))
                .collect();
            let (images, labels) = normalize_semantic_pairs(&target, &refs, &masks);
            let raw = predict(&images, &labels)?;
            let rgb = denormalize(&raw);
            let input_pixels = SIDE * SIDE;
            let scale_x = SIDE as f32 / width as f32;
            let scale_y = SIDE as f32 / height as f32;
            let prediction = (0..pixels).map(|index| {
                let x = (((index % width) as f32 * scale_x) as usize).min(SIDE - 1);
                let y = (((index / width) as f32 * scale_y) as usize).min(SIDE - 1);
                let source = y * SIDE + x;
                [
                    rgb[source],
                    rgb[source + input_pixels],
                    rgb[source + 2 * input_pixels],
                ]
            });
            result.mask = semantic_argmin(prediction, &colors[..classes], pixels);
        }
    }
    result.inference_latency_ms = start.elapsed().as_secs_f64() * 1000.0;
    Ok(result)
}

fn normalize_semantic_pairs(
    target: &[u8],
    refs: &[Vec<u8>],
    masks: &[Vec<[u8; 3]>],
) -> (Vec<f32>, Vec<f32>) {
    let mut images = Vec::with_capacity(2 * refs.len() * target.len());
    let mut labels = Vec::with_capacity(images.capacity());
    for (reference, mask) in refs.iter().zip(masks) {
        for c in 0..3 {
            let normalize = |value: u8| (f32::from(value) / 255.0 - MEAN[c]) / STD[c];
            images.extend(reference[c..].iter().step_by(3).copied().map(normalize));
            images.extend(target[c..].iter().step_by(3).copied().map(normalize));
            labels.extend(mask.iter().map(|pixel| normalize(pixel[c])));
            labels.extend(std::iter::repeat_n(normalize(0), mask.len()));
        }
    }
    (images, labels)
}
