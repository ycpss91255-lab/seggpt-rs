use seggpt_rs::{Input, Mode, Pixels, SegGpt};
use std::path::Path;

#[test]
fn cpu_instance_n1_returns_white_square_in_target() {
    let directory = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/synthetic");
    let mut model = SegGpt::with_cpu(directory);
    let mut rgb = vec![0; 448 * 448 * 3];
    for y in 80..144 {
        for x in 192..256 {
            let offset = (y * 448 + x) * 3;
            rgb[offset..offset + 3].fill(255);
        }
    }
    let target = Input {
        shape: &[448, 448, 3],
        data: Pixels::U8(&rgb),
    };
    let reference = Input {
        shape: &[1, 1, 3],
        data: Pixels::U8(&[0; 3]),
    };
    let mask = Input {
        shape: &[1, 1],
        data: Pixels::Bool(&[true]),
    };

    let result = model
        .infer(target, &[reference], &[mask], Mode::Instance, None)
        .unwrap();

    assert_eq!(result.shape, [1, 448, 448]);
    assert_eq!(result.mask.len(), 448 * 448);
    for (i, &pixel) in result.mask.iter().enumerate() {
        let (x, y) = (i % 448, i / 448);
        let expected = (192..256).contains(&x) && (80..144).contains(&y);
        assert_eq!(pixel, expected, "x={x}, y={y}");
    }
}
