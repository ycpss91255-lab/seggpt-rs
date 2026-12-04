use crate::api::*;
use serde_json::{json, Value};

fn fixture() -> Value {
    serde_json::from_str(include_str!("../tests/fixtures/api.json")).unwrap()
}

#[test]
fn python_palette() {
    assert_eq!(json!(palette(2)), fixture()["palette"]);
    assert_eq!(palette(1), [[255; 3], [0; 3]]);
}

fn fixture_masks(golden: &Value) -> Vec<Vec<u8>> {
    let masks: Vec<Vec<Vec<u8>>> = serde_json::from_value(golden["masks"].clone()).unwrap();
    masks
        .into_iter()
        .map(|mask| mask.into_iter().flatten().collect())
        .collect()
}

fn fixture_ids(golden: &Value) -> Vec<i64> {
    serde_json::from_value(golden["ids"].clone()).unwrap()
}

#[test]
fn python_instance_masks_merge_duplicates_and_ignore_negative_ids() {
    let golden = fixture();
    let actual = instance_masks(&fixture_masks(&golden), &fixture_ids(&golden), 2);
    let expected: Vec<Vec<Vec<u8>>> = serde_json::from_value(golden["instance"].clone()).unwrap();
    assert_eq!(
        actual,
        expected
            .into_iter()
            .map(|mask| mask.concat())
            .collect::<Vec<_>>()
    );
}

#[test]
fn python_semantic_colors_preserve_overlap_order() {
    let golden = fixture();
    let actual = semantic_colors(&fixture_masks(&golden), &fixture_ids(&golden), &palette(2));
    let expected: Vec<Vec<[u8; 3]>> = serde_json::from_value(golden["semantic"].clone()).unwrap();
    assert_eq!(actual, expected.concat());
}

#[test]
fn python_semantic_equal_area_overlap_keeps_later_class() {
    let golden = fixture();
    let tie = &golden["equal_area_overlap"];
    assert!(tie.is_object(), "缺少 Python 產生的面積平手 fixture");
    let actual = semantic_colors(&fixture_masks(tie), &fixture_ids(tie), &palette(2));
    let expected: Vec<Vec<[u8; 3]>> = serde_json::from_value(tie["semantic"].clone()).unwrap();
    assert_eq!(actual, expected.concat());
}

#[test]
fn python_semantic_argmin_uses_uint8_subtraction_and_first_tie() {
    let golden = fixture();
    let prediction: Vec<[u8; 3]> = serde_json::from_value(golden["prediction"].clone()).unwrap();
    let actual = semantic_argmin(prediction, &palette(2)[..2], 4);
    assert_eq!(
        json!(actual.chunks_exact(4).collect::<Vec<_>>()),
        golden["argmin"]
    );
    assert_eq!(
        semantic_argmin([[10; 3]], &[[0; 3], [0; 3]], 1),
        [true, false]
    );
}

#[test]
fn class_ids_check_implicit_counts_and_explicit_lengths() {
    assert_eq!(class_ids(&[2, 2], None).unwrap(), (2, vec![vec![0, 1]; 2]));
    assert!(class_ids(&[1, 2], None).is_err());
    assert!(class_ids(&[1, 2], Some(&[&[0]])).is_err());
    assert!(class_ids(&[1, 2], Some(&[&[0], &[0]])).is_err());
    assert_eq!(
        class_ids(&[1, 2], Some(&[&[-7], &[2, 2]])).unwrap(),
        (3, vec![vec![-7], vec![2, 2]])
    );
    assert_eq!(class_ids(&[1], Some(&[&[-7]])).unwrap().0, 0);
}

#[test]
fn validates_input_shape_dtype_range_and_resolution() {
    let rgb = Input {
        shape: &[1, 2, 3],
        data: Pixels::U8(&[0; 6]),
    };
    assert_eq!(image_dimensions(rgb).unwrap(), (2, 1));
    assert!(image_dimensions(Input {
        shape: &[1, 2, 1],
        ..rgb
    })
    .is_err());
    assert!(image_dimensions(Input {
        shape: &[1, 3, 3],
        ..rgb
    })
    .is_err());
    assert!(image_dimensions(Input {
        data: Pixels::Bool(&[true; 6]),
        ..rgb
    })
    .is_err());
    assert!(image_dimensions(Input {
        data: Pixels::F32(&[f32::NAN; 6]),
        ..rgb
    })
    .is_err());
    let mask = Input {
        shape: &[1, 2],
        data: Pixels::Bool(&[true, false]),
    };
    assert_eq!(mask_channels(mask, (2, 1)).unwrap(), 1);
    assert!(mask_channels(mask, (1, 2)).is_err());
    assert!(mask_channels(
        Input {
            shape: &[1, 1, 1, 2],
            ..mask
        },
        (2, 1)
    )
    .is_err());
    assert!(mask_channels(
        Input {
            data: Pixels::F32(&[1.1, 0.0]),
            ..mask
        },
        (2, 1)
    )
    .is_err());
    assert!(mask_channels(
        Input {
            data: Pixels::F32(&[-0.1, 0.0]),
            ..mask
        },
        (2, 1)
    )
    .is_err());
    assert_eq!(
        to_bytes(Pixels::F32(&[0.001, 0.5, 1.0])).as_ref(),
        [0, 127, 255]
    );
}

#[test]
fn rejects_unpaired_or_empty_prompts() {
    let rgb = Input {
        shape: &[1, 1, 3],
        data: Pixels::U8(&[0; 3]),
    };
    assert!(validate_prompts(&[rgb], &[])
        .unwrap_err()
        .contains("length mismatch"));
    assert!(validate_prompts(&[], &[]).is_err());
}

#[test]
fn infer_produces_chw_bool_and_keeps_calls_independent() {
    let rgb = Input {
        shape: &[1, 2, 3],
        data: Pixels::U8(&[0; 6]),
    };
    let mask = Input {
        shape: &[2, 1, 2],
        data: Pixels::Bool(&[true, false, false, true]),
    };
    let mut seen = Vec::new();
    let mut forward = |mode, n, images: &[f32], labels: &[f32]| {
        assert_eq!(n, 3);
        assert_eq!(images.len(), 3 * 3 * 2 * 448 * 448);
        assert_eq!(images.len(), labels.len());
        seen.push(mode);
        Ok((vec![0.0; 3 * 448 * 448], 12.0))
    };
    let result = infer_with(
        rgb,
        &[rgb; 3],
        &[mask; 3],
        Mode::Instance,
        None,
        &mut forward,
    )
    .unwrap();
    assert_eq!(result.shape, [2, 1, 2]);
    assert_eq!(result.mask, [true; 4]);
    assert_eq!(result.class_id, [0, 1]);
    assert!(result.inference_latency_ms > 0.0);
    assert_eq!(result.gpu_mem_mb, 12.0);

    let result = infer_with(
        rgb,
        &[rgb; 3],
        &[mask; 3],
        Mode::Semantic,
        None,
        &mut forward,
    )
    .unwrap();
    assert_eq!(result.shape, [2, 1, 2]);
    assert!(result
        .mask
        .chunks_exact(2)
        .all(|plane| plane[0] == plane[1]));
    assert_ne!(result.mask[0], result.mask[2]);
    let result = infer_with(
        rgb,
        &[rgb; 3],
        &[mask; 3],
        Mode::Instance,
        Some(&[&[-7, -3][..]; 3]),
        &mut forward,
    )
    .unwrap();
    assert_eq!(result.shape, [0, 1, 2]);
    assert!(result.mask.is_empty());
    assert!(result.class_id.is_empty());
    assert_eq!(seen, [Mode::Instance, Mode::Instance, Mode::Semantic]);
}

#[test]
fn inference_serializes_to_flat_chw_json() {
    let output = Inference {
        mask: vec![false, true, true, false],
        shape: [2, 1, 2],
        class_id: vec![0, 1],
        inference_latency_ms: 1.25,
        gpu_mem_mb: 2.5,
    };

    assert_eq!(
        serde_json::to_value(output).unwrap(),
        json!({
            "mask": [false, true, true, false],
            "shape": [2, 1, 2],
            "class_id": [0, 1],
            "inference_latency_ms": 1.25,
            "gpu_mem_mb": 2.5
        })
    );
}
