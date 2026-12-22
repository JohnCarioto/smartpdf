//! Native Rust image-to-PDF engine for `smartpdf`.
//!
//! Exposes `smartpdf._native.images_to_pdf` via PyO3. Images are processed in
//! bounded parallel chunks using `rayon`, lossless-passthrough JPEGs are
//! embedded verbatim with `/DCTDecode`, and other images are decoded, EXIF
//! auto-oriented (JPEG only), alpha-composited onto white, and compressed with
//! `/FlateDecode`.

use std::fs;
use std::io::Write;
use std::path::Path;

use flate2::write::ZlibEncoder;
use flate2::Compression;
use image::DynamicImage;
use lopdf::{dictionary, Document, Object, Stream, StringFormat};
use rayon::prelude::*;

/// PDF default user-space unit: 72 points per inch (ISO 32000-1).
pub const PDF_POINTS_PER_INCH: f64 = 72.0;

/// Exact conversion factor from millimeters to PDF points (72 / 25.4).
pub const MM_TO_PT: f64 = 72.0 / 25.4;

/// Standard A4 page dimensions in PDF points (210 x 297 mm).
pub const PAGE_SIZE_A4_PT: (f64, f64) = (595.28, 841.89);

/// Standard US Letter page dimensions in PDF points (8.5 x 11 in).
pub const PAGE_SIZE_LETTER_PT: (f64, f64) = (612.0, 792.0);

/// Number of images decoded concurrently per rayon chunk to bound peak decoded
/// RGB pixel buffer memory (note: `lopdf::Document` still retains compressed
/// PDF streams in memory until `save()`).
pub const RUST_CHUNK_SIZE: usize = 8;

/// Supported page size modes.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PageSize {
    Fit,
    A4,
    Letter,
}

impl PageSize {
    pub fn parse(value: &str) -> Result<Self, String> {
        match value.to_ascii_lowercase().as_str() {
            "fit" => Ok(Self::Fit),
            "a4" => Ok(Self::A4),
            "letter" => Ok(Self::Letter),
            other => Err(format!(
                "invalid page_size '{other}': expected 'fit', 'a4', or 'letter'"
            )),
        }
    }

    pub fn fixed_dimensions_pt(self) -> Option<(f64, f64)> {
        match self {
            Self::Fit => None,
            Self::A4 => Some(PAGE_SIZE_A4_PT),
            Self::Letter => Some(PAGE_SIZE_LETTER_PT),
        }
    }
}

/// Supported image placement modes for fixed page sizes (`a4`, `letter`).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FitMode {
    Contain,
    Cover,
    Stretch,
}

impl FitMode {
    pub fn parse(value: &str) -> Result<Self, String> {
        match value.to_ascii_lowercase().as_str() {
            "contain" => Ok(Self::Contain),
            "cover" => Ok(Self::Cover),
            "stretch" => Ok(Self::Stretch),
            other => Err(format!(
                "invalid fit mode '{other}': expected 'contain', 'cover', or 'stretch'"
            )),
        }
    }
}

/// Compute image placement `(x, y, w, h)` in PDF points (bottom-left origin)
/// inside a page of size `page_pt` with uniform `margin_pt`.
pub fn place(
    img_px: (f64, f64),
    page_pt: (f64, f64),
    margin_pt: f64,
    fit: FitMode,
) -> (f64, f64, f64, f64) {
    let (img_w, img_h) = img_px;
    let (page_w, page_h) = page_pt;
    let avail_w = page_w - 2.0 * margin_pt;
    let avail_h = page_h - 2.0 * margin_pt;

    match fit {
        FitMode::Contain => {
            let scale = (avail_w / img_w).min(avail_h / img_h);
            let w = img_w * scale;
            let h = img_h * scale;
            let x = margin_pt + (avail_w - w) / 2.0;
            let y = margin_pt + (avail_h - h) / 2.0;
            (x, y, w, h)
        }
        FitMode::Cover => {
            let scale = (avail_w / img_w).max(avail_h / img_h);
            let w = img_w * scale;
            let h = img_h * scale;
            let x = margin_pt + (avail_w - w) / 2.0;
            let y = margin_pt + (avail_h - h) / 2.0;
            (x, y, w, h)
        }
        FitMode::Stretch => (margin_pt, margin_pt, avail_w, avail_h),
    }
}

/// Convert pixel dimensions to PDF points at the given DPI.
pub fn pixels_to_points(px: u32, dpi: u32) -> f64 {
    (px as f64) * (PDF_POINTS_PER_INCH / (dpi as f64))
}

/// Metadata extracted from JPEG markers without decoding image pixels.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct JpegHeaderInfo {
    pub width: u32,
    pub height: u32,
    pub precision: u8,
    pub components: u8,
    pub sof_marker: u8,
    /// Normalized EXIF orientation in `1..=8` (missing, `0`, or `>8` -> `1`).
    pub orientation: u16,
    /// Present quantization table (`DQT`, `0xFFDB`).
    pub has_dqt: bool,
    /// Present Huffman table (`DHT`, `0xFFC4`).
    pub has_dht: bool,
    /// Present valid Start of Scan (`SOS`, `0xFFDA`) header.
    pub has_sos: bool,
    /// Non-empty scan data terminated by an End of Image (`EOI`, `0xFFD9`).
    pub has_eoi: bool,
    /// Non-empty scan data terminated by a trailing `EOI` at the end of the file.
    pub has_trailing_eoi: bool,
    /// Structural marker framing error detected while scanning the stream.
    pub malformed: bool,
}

impl JpegHeaderInfo {
    /// Returns true if the JPEG can be embedded verbatim as `/DCTDecode`.
    ///
    /// Requires an unrotated 8-bit grayscale/RGB baseline (`SOF0`) or
    /// progressive (`SOF2`) JPEG that also contains quantization tables
    /// (`DQT`), Huffman tables (`DHT`), a valid `SOS` scan, and a trailing
    /// `EOI` marker. Any JPEG failing this check falls back to full decoding
    /// (or rejects truncated/malformed streams) so corrupt JPEGs return an error.
    pub fn is_passthrough_eligible(&self) -> bool {
        let valid_sof = self.sof_marker == 0xC0 || self.sof_marker == 0xC2;
        let valid_color = self.components == 1 || self.components == 3;
        valid_sof
            && self.precision == 8
            && valid_color
            && self.width > 0
            && self.height > 0
            && self.orientation == 1
            && !self.malformed
            && self.has_dqt
            && self.has_dht
            && self.has_sos
            && self.has_trailing_eoi
    }
}

fn is_jpeg_extension(path: &Path) -> bool {
    path.extension()
        .and_then(|ext| ext.to_str())
        .map(|ext| matches!(ext.to_ascii_lowercase().as_str(), "jpg" | "jpeg"))
        .unwrap_or(false)
}

/// Parse an EXIF APP1 payload (starting after the 2-byte length field) and
/// return the raw Orientation tag (`0x0112`) value if present.
pub fn parse_exif_orientation_from_app1(payload: &[u8]) -> Option<u16> {
    // Must start with "Exif\0\0" followed by an 8-byte TIFF header.
    if payload.len() < 14 || &payload[0..6] != b"Exif\0\0" {
        return None;
    }
    let tiff = &payload[6..];
    let little_endian = match &tiff[0..2] {
        b"II" => true,
        b"MM" => false,
        _ => return None,
    };

    // All offsets come from untrusted file data: use checked arithmetic so a
    // hostile IFD offset can never overflow (notably on 32-bit targets).
    let read_u16 = |offset: usize| -> Option<u16> {
        let bytes: [u8; 2] = tiff.get(offset..offset.checked_add(2)?)?.try_into().ok()?;
        Some(if little_endian {
            u16::from_le_bytes(bytes)
        } else {
            u16::from_be_bytes(bytes)
        })
    };

    let read_u32 = |offset: usize| -> Option<u32> {
        let bytes: [u8; 4] = tiff.get(offset..offset.checked_add(4)?)?.try_into().ok()?;
        Some(if little_endian {
            u32::from_le_bytes(bytes)
        } else {
            u32::from_be_bytes(bytes)
        })
    };

    if read_u16(2)? != 0x002A {
        return None;
    }

    let ifd0_offset = usize::try_from(read_u32(4)?).ok()?;
    let entry_count = read_u16(ifd0_offset)? as usize;

    for i in 0..entry_count {
        let entry_offset = ifd0_offset.checked_add(2)?.checked_add(i.checked_mul(12)?)?;
        if entry_offset.checked_add(12)? > tiff.len() {
            break;
        }
        let tag = read_u16(entry_offset)?;
        if tag == 0x0112 {
            let field_type = read_u16(entry_offset + 2)?;
            // Type 3 = SHORT (u16), stored in the first 2 bytes of the value field.
            if field_type == 3 {
                return read_u16(entry_offset + 8);
            }
            // Type 4 = LONG (u32), tolerate gracefully if within u16 range.
            if field_type == 4 {
                let val = read_u32(entry_offset + 8)?;
                return u16::try_from(val).ok();
            }
            return None;
        }
    }
    None
}

/// Normalize an EXIF orientation tag value: `1..=8` stays as-is, while `0` or
/// `> 8` is treated as `1` (identity, no rotation).
pub fn normalize_exif_orientation(raw: Option<u16>) -> u16 {
    match raw {
        Some(v) if (1..=8).contains(&v) => v,
        _ => 1,
    }
}

/// Inspect a JPEG byte stream for SOF dimensions/color info, EXIF orientation,
/// and structural integrity markers (`DQT`, `DHT`, `SOS`, trailing `EOI`).
/// Returns `None` if the bytes do not contain a parseable JPEG frame header.
pub fn parse_jpeg_header(bytes: &[u8]) -> Option<JpegHeaderInfo> {
    if bytes.len() < 4 || bytes[0] != 0xFF || bytes[1] != 0xD8 {
        return None;
    }

    let mut pos = 2usize;
    let mut orientation_raw: Option<u16> = None;
    let mut sof_info: Option<(u8, u8, u32, u32, u8)> = None;
    let mut has_dqt = false;
    let mut has_dht = false;
    let mut has_sos = false;
    let mut has_eoi = false;
    let mut has_trailing_eoi = false;
    let mut malformed = false;
    let mut in_scan = false;
    let mut scan_data_bytes = 0usize;

    while pos < bytes.len() {
        let marker = if in_scan {
            if bytes[pos] != 0xFF {
                scan_data_bytes += 1;
                pos += 1;
                continue;
            }
            if pos + 1 >= bytes.len() {
                malformed = true;
                break;
            }
            if bytes[pos + 1] == 0x00 {
                // Byte-stuffed literal 0xFF inside entropy-coded scan data.
                scan_data_bytes += 2;
                pos += 2;
                continue;
            }
            while pos < bytes.len() && bytes[pos] == 0xFF {
                pos += 1;
            }
            if pos >= bytes.len() {
                malformed = true;
                break;
            }
            let m = bytes[pos];
            pos += 1;
            if m == 0x00 {
                scan_data_bytes += 1;
                continue;
            }
            if (0xD0..=0xD7).contains(&m) {
                // Restart marker (RST0..RST7) stays within the scan.
                continue;
            }
            in_scan = false;
            m
        } else {
            if bytes[pos] != 0xFF {
                malformed = true;
                break;
            }
            while pos < bytes.len() && bytes[pos] == 0xFF {
                pos += 1;
            }
            if pos >= bytes.len() {
                malformed = true;
                break;
            }
            let m = bytes[pos];
            pos += 1;
            m
        };

        // End of Image (EOI).
        if marker == 0xD9 {
            if has_sos && scan_data_bytes > 0 && !malformed {
                has_eoi = true;
                if pos == bytes.len() {
                    has_trailing_eoi = true;
                }
            }
            break;
        }

        // Unexpected nested SOI or stuffed 0x00 in marker stream.
        if marker == 0x00 || marker == 0xD8 {
            malformed = true;
            break;
        }

        // Standalone markers without a length field (TEM, RST0..RST7).
        if marker == 0x01 || (0xD0..=0xD7).contains(&marker) {
            continue;
        }

        if pos + 2 > bytes.len() {
            malformed = true;
            break;
        }
        let seg_len = u16::from_be_bytes([bytes[pos], bytes[pos + 1]]) as usize;
        if seg_len < 2 || pos + seg_len > bytes.len() {
            malformed = true;
            break;
        }
        let payload = &bytes[pos + 2..pos + seg_len];
        pos += seg_len;

        match marker {
            // DQT: Quantization table (at least 1 header byte + 64 table entries).
            0xDB => {
                if payload.len() >= 65 {
                    has_dqt = true;
                } else {
                    malformed = true;
                    break;
                }
            }
            // DHT: Huffman table (at least 1 header byte + 16 bit-length counts).
            0xC4 => {
                if payload.len() >= 17 {
                    has_dht = true;
                } else {
                    malformed = true;
                    break;
                }
            }
            // APP1 (EXIF)
            0xE1 => {
                if orientation_raw.is_none() {
                    if let Some(val) = parse_exif_orientation_from_app1(payload) {
                        orientation_raw = Some(val);
                    }
                }
            }
            // SOS: Start of Scan (1 byte Ns + 2*Ns component selectors + 3 spectral/approx bytes).
            0xDA => {
                if !payload.is_empty() {
                    let ns = payload[0] as usize;
                    if ns >= 1 && payload.len() == 1 + 2 * ns + 3 {
                        has_sos = true;
                        in_scan = true;
                    } else {
                        malformed = true;
                        break;
                    }
                } else {
                    malformed = true;
                    break;
                }
            }
            // Start of Frame markers (exclude DHT=0xC4, JPG=0xC8, DAC=0xCC).
            0xC0..=0xC3 | 0xC5..=0xC7 | 0xC9..=0xCB | 0xCD..=0xCF => {
                if payload.len() >= 6 && sof_info.is_none() {
                    let precision = payload[0];
                    let height = u16::from_be_bytes([payload[1], payload[2]]) as u32;
                    let width = u16::from_be_bytes([payload[3], payload[4]]) as u32;
                    let components = payload[5];
                    if payload.len() == 6 + 3 * (components as usize) {
                        sof_info = Some((marker, precision, width, height, components));
                    } else {
                        malformed = true;
                        break;
                    }
                }
            }
            _ => {}
        }
    }

    let (sof_marker, precision, width, height, components) = sof_info?;
    Some(JpegHeaderInfo {
        width,
        height,
        precision,
        components,
        sof_marker,
        orientation: normalize_exif_orientation(orientation_raw),
        has_dqt,
        has_dht,
        has_sos,
        has_eoi,
        has_trailing_eoi,
        malformed,
    })
}

/// Apply EXIF orientation (`1..=8`) to a decoded image.
pub fn apply_exif_orientation(img: DynamicImage, orientation: u16) -> DynamicImage {
    match orientation {
        2 => img.fliph(),
        3 => img.rotate180(),
        4 => img.flipv(),
        5 => img.rotate90().fliph(),
        6 => img.rotate90(),
        7 => img.rotate270().fliph(),
        8 => img.rotate270(),
        _ => img,
    }
}

/// Composite an image's RGBA pixels onto an opaque white (`#FFFFFF`) matte and
/// return packed RGB8 bytes.
pub fn composite_onto_white_rgb8(img: &DynamicImage) -> (u32, u32, Vec<u8>) {
    if !img.color().has_alpha() {
        // Opaque images: convert directly and skip the RGBA intermediate buffer.
        let rgb = img.to_rgb8();
        let (w, h) = rgb.dimensions();
        return (w, h, rgb.into_raw());
    }
    let rgba = img.to_rgba8();
    let (w, h) = rgba.dimensions();
    let mut rgb = Vec::with_capacity((w as usize) * (h as usize) * 3);
    for pixel in rgba.pixels() {
        let [r, g, b, a] = pixel.0;
        if a == 255 {
            rgb.push(r);
            rgb.push(g);
            rgb.push(b);
        } else if a == 0 {
            rgb.push(255);
            rgb.push(255);
            rgb.push(255);
        } else {
            let alpha = a as u32;
            let inv = 255 - alpha;
            rgb.push(((r as u32 * alpha + 255 * inv + 127) / 255) as u8);
            rgb.push(((g as u32 * alpha + 255 * inv + 127) / 255) as u8);
            rgb.push(((b as u32 * alpha + 255 * inv + 127) / 255) as u8);
        }
    }
    (w, h, rgb)
}

/// Prepared PDF image XObject data ready to be added to a `lopdf::Document`.
struct PreparedImage {
    width: u32,
    height: u32,
    color_space: &'static str,
    filter: &'static str,
    stream_bytes: Vec<u8>,
}

fn prepare_image(path_str: &str) -> Result<PreparedImage, String> {
    let path = Path::new(path_str);
    let raw_bytes = fs::read(path)
        .map_err(|err| format!("failed to read image '{path_str}': {err}"))?;

    let is_jpeg = is_jpeg_extension(path);

    // Inspect JPEG header for EXIF orientation and lossless /DCTDecode passthrough.
    let jpeg_header = if is_jpeg {
        parse_jpeg_header(&raw_bytes)
    } else {
        None
    };

    if let Some(info) = jpeg_header {
        if info.is_passthrough_eligible() {
            let color_space = if info.components == 1 {
                "DeviceGray"
            } else {
                "DeviceRGB"
            };
            return Ok(PreparedImage {
                width: info.width,
                height: info.height,
                color_space,
                filter: "DCTDecode",
                stream_bytes: raw_bytes,
            });
        }
        // Reject truncated or structurally malformed JPEG streams explicitly
        // because image/zune-jpeg decodes truncated scans leniently by default.
        if info.malformed || !info.has_eoi {
            return Err(format!(
                "failed to decode image '{path_str}': truncated or malformed JPEG stream"
            ));
        }
    }

    // Fallback: decode image, apply JPEG-only EXIF orientation, matte alpha on
    // white, and zlib-compress into /FlateDecode.
    let decoded = image::load_from_memory(&raw_bytes)
        .map_err(|err| format!("failed to decode image '{path_str}': {err}"))?;

    let oriented = if let Some(info) = jpeg_header {
        apply_exif_orientation(decoded, info.orientation)
    } else {
        decoded
    };

    let (width, height, rgb_bytes) = composite_onto_white_rgb8(&oriented);
    drop(oriented);

    let mut encoder = ZlibEncoder::new(Vec::new(), Compression::default());
    encoder
        .write_all(&rgb_bytes)
        .map_err(|err| format!("failed to compress image '{path_str}': {err}"))?;
    let compressed = encoder
        .finish()
        .map_err(|err| format!("failed to finalize compression for '{path_str}': {err}"))?;
    // Uncompressed RGB8 buffer is dropped here before returning from the worker.
    drop(rgb_bytes);

    Ok(PreparedImage {
        width,
        height,
        color_space: "DeviceRGB",
        filter: "FlateDecode",
        stream_bytes: compressed,
    })
}

/// Encode a PDF text string: plain ASCII bytes when ASCII, or UTF-16BE with
/// BOM (`0xFE 0xFF`) for arbitrary Unicode strings.
fn pdf_text_string(value: &str) -> Object {
    if value.is_ascii() {
        Object::String(value.as_bytes().to_vec(), StringFormat::Literal)
    } else {
        let mut bytes = Vec::with_capacity(2 + value.len() * 2);
        bytes.push(0xFE);
        bytes.push(0xFF);
        for unit in value.encode_utf16() {
            bytes.extend_from_slice(&unit.to_be_bytes());
        }
        Object::String(bytes, StringFormat::Literal)
    }
}

/// Core pure-Rust implementation of `images_to_pdf`.
#[allow(clippy::too_many_arguments)]
pub fn images_to_pdf_impl(
    paths: &[String],
    output: &str,
    dpi: u32,
    page_size_str: &str,
    margin_mm: f64,
    fit_str: &str,
    title: Option<&str>,
    author: Option<&str>,
    producer: &str,
) -> Result<usize, String> {
    if paths.is_empty() {
        return Err("no input images provided".to_string());
    }
    if dpi == 0 {
        return Err("dpi must be greater than 0".to_string());
    }
    if !margin_mm.is_finite() || margin_mm < 0.0 {
        return Err(format!("margin_mm must be >= 0, got {margin_mm}"));
    }

    let page_size = PageSize::parse(page_size_str)?;
    let fit_mode = FitMode::parse(fit_str)?;
    let margin_pt = margin_mm * MM_TO_PT;

    if let Some((pw, ph)) = page_size.fixed_dimensions_pt() {
        if 2.0 * margin_pt >= pw.min(ph) {
            return Err(format!(
                "margin {margin_mm} mm is too large for page size '{page_size_str}'"
            ));
        }
    }

    let mut doc = Document::with_version("1.5");
    let pages_id = doc.new_object_id();
    let mut page_ids: Vec<Object> = Vec::with_capacity(paths.len());

    // Process images in bounded parallel chunks so decoded RGB buffers are
    // dropped after each chunk.
    for chunk in paths.chunks(RUST_CHUNK_SIZE) {
        // Collect every result, then surface the first failure in input order
        // so the reported file is deterministic regardless of thread timing.
        let prepared_chunk: Vec<PreparedImage> = chunk
            .par_iter()
            .map(|p| prepare_image(p))
            .collect::<Vec<Result<PreparedImage, String>>>()
            .into_iter()
            .collect::<Result<Vec<_>, _>>()?;

        for prepared in prepared_chunk {
            let xobj_dict = dictionary! {
                "Type" => "XObject",
                "Subtype" => "Image",
                "Width" => prepared.width as i64,
                "Height" => prepared.height as i64,
                "ColorSpace" => prepared.color_space,
                "BitsPerComponent" => 8,
                "Filter" => prepared.filter,
            };
            let image_id = doc.add_object(Stream::new(xobj_dict, prepared.stream_bytes));

            let resources_id = doc.add_object(dictionary! {
                "XObject" => dictionary! {
                    "Im0" => image_id,
                },
            });

            let (page_w, page_h, content_str) = match page_size.fixed_dimensions_pt() {
                None => {
                    let img_w_pt = pixels_to_points(prepared.width, dpi);
                    let img_h_pt = pixels_to_points(prepared.height, dpi);
                    let pw = img_w_pt + 2.0 * margin_pt;
                    let ph = img_h_pt + 2.0 * margin_pt;
                    let content = format!(
                        "q\n{img_w_pt:.4} 0 0 {img_h_pt:.4} {margin_pt:.4} {margin_pt:.4} cm\n/Im0 Do\nQ\n"
                    );
                    (pw, ph, content)
                }
                Some((pw, ph)) => {
                    let (x, y, w, h) = place(
                        (prepared.width as f64, prepared.height as f64),
                        (pw, ph),
                        margin_pt,
                        fit_mode,
                    );
                    let avail_w = pw - 2.0 * margin_pt;
                    let avail_h = ph - 2.0 * margin_pt;
                    let content = format!(
                        "q\n{margin_pt:.4} {margin_pt:.4} {avail_w:.4} {avail_h:.4} re W n\n{w:.4} 0 0 {h:.4} {x:.4} {y:.4} cm\n/Im0 Do\nQ\n"
                    );
                    (pw, ph, content)
                }
            };

            let content_id = doc.add_object(Stream::new(dictionary! {}, content_str.into_bytes()));
            let page_id = doc.add_object(dictionary! {
                "Type" => "Page",
                "Parent" => pages_id,
                "MediaBox" => vec![
                    0.0_f32.into(),
                    0.0_f32.into(),
                    (page_w as f32).into(),
                    (page_h as f32).into(),
                ],
                "Resources" => resources_id,
                "Contents" => content_id,
            });
            page_ids.push(page_id.into());
        }
    }

    let page_count = page_ids.len();
    doc.objects.insert(
        pages_id,
        Object::Dictionary(dictionary! {
            "Type" => "Pages",
            "Kids" => page_ids,
            "Count" => page_count as i64,
        }),
    );

    let catalog_id = doc.add_object(dictionary! {
        "Type" => "Catalog",
        "Pages" => pages_id,
    });
    doc.trailer.set("Root", catalog_id);

    // Populate PDF /Info metadata dictionary.
    let mut info_dict = dictionary! {
        "Producer" => pdf_text_string(producer),
    };
    if let Some(t) = title {
        info_dict.set("Title", pdf_text_string(t));
    }
    if let Some(a) = author {
        info_dict.set("Author", pdf_text_string(a));
    }
    let info_id = doc.add_object(info_dict);
    doc.trailer.set("Info", info_id);

    doc.save(output)
        .map_err(|err| format!("failed to write output PDF '{output}': {err}"))?;

    Ok(page_count)
}

// Keep PyO3 CPython symbols out of `cargo test` binaries so `cargo test` links
// cleanly without needing `-lpython`.
#[cfg(not(test))]
mod py_bindings {
    use pyo3::exceptions::PyRuntimeError;
    use pyo3::prelude::*;

    use crate::images_to_pdf_impl;

    /// Convert a list of image paths into a single PDF file.
    ///
    /// Releases the GIL while decoding and building the PDF. Returns the number
    /// of pages written.
    #[pyfunction]
    #[pyo3(signature = (
        paths,
        output,
        dpi = 150,
        page_size = "fit",
        margin_mm = 0.0,
        fit = "contain",
        title = None,
        author = None,
        producer = "smartpdf 0.1.0"
    ))]
    #[allow(clippy::too_many_arguments)]
    fn images_to_pdf(
        py: Python<'_>,
        paths: Vec<String>,
        output: String,
        dpi: u32,
        page_size: &str,
        margin_mm: f64,
        fit: &str,
        title: Option<String>,
        author: Option<String>,
        producer: &str,
    ) -> PyResult<usize> {
        let page_size_owned = page_size.to_string();
        let fit_owned = fit.to_string();
        let producer_owned = producer.to_string();

        py.allow_threads(move || {
            images_to_pdf_impl(
                &paths,
                &output,
                dpi,
                &page_size_owned,
                margin_mm,
                &fit_owned,
                title.as_deref(),
                author.as_deref(),
                &producer_owned,
            )
        })
        .map_err(PyRuntimeError::new_err)
    }

    #[pymodule]
    fn _native(m: &Bound<'_, PyModule>) -> PyResult<()> {
        m.add_function(wrap_pyfunction!(images_to_pdf, m)?)?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use image::{Rgba, RgbaImage};

    #[test]
    fn test_place_reference_a4_contain() {
        let margin_pt = 10.0 * MM_TO_PT;
        let (x, y, w, h) = place((200.0, 100.0), PAGE_SIZE_A4_PT, margin_pt, FitMode::Contain);
        assert!((x - 28.35).abs() <= 0.02, "x={x}");
        assert!((y - 286.30).abs() <= 0.02, "y={y}");
        assert!((w - 538.58).abs() <= 0.02, "w={w}");
        assert!((h - 269.29).abs() <= 0.02, "h={h}");
    }

    #[test]
    fn test_place_cover_and_stretch() {
        let margin_pt = 10.0 * MM_TO_PT;
        let avail_w = PAGE_SIZE_A4_PT.0 - 2.0 * margin_pt;
        let avail_h = PAGE_SIZE_A4_PT.1 - 2.0 * margin_pt;

        let (cx, cy, cw, ch) = place((200.0, 100.0), PAGE_SIZE_A4_PT, margin_pt, FitMode::Cover);
        assert!((ch - avail_h).abs() <= 0.01);
        assert!((cw - avail_h * 2.0).abs() <= 0.01);
        assert!((cy - margin_pt).abs() <= 0.01);
        assert!(cx < margin_pt);

        let (sx, sy, sw, sh) = place((200.0, 100.0), PAGE_SIZE_A4_PT, margin_pt, FitMode::Stretch);
        assert!((sx - margin_pt).abs() <= 0.01);
        assert!((sy - margin_pt).abs() <= 0.01);
        assert!((sw - avail_w).abs() <= 0.01);
        assert!((sh - avail_h).abs() <= 0.01);
    }

    #[test]
    fn test_pixels_to_points_150_dpi() {
        assert!((pixels_to_points(150, 150) - 72.0).abs() < 1e-9);
        assert!((pixels_to_points(200, 150) - 96.0).abs() < 1e-9);
        assert!((pixels_to_points(100, 150) - 48.0).abs() < 1e-9);
    }

    #[test]
    fn test_alpha_composite_onto_white() {
        let mut rgba = RgbaImage::new(2, 1);
        // Fully transparent black -> white (255, 255, 255)
        rgba.put_pixel(0, 0, Rgba([0, 0, 0, 0]));
        // 50% red (255, 0, 0, 128) onto white -> ~(255, 127, 127)
        rgba.put_pixel(1, 0, Rgba([255, 0, 0, 128]));
        let (w, h, rgb) = composite_onto_white_rgb8(&DynamicImage::ImageRgba8(rgba));
        assert_eq!((w, h), (2, 1));
        assert_eq!(&rgb[0..3], &[255, 255, 255]);
        assert_eq!(rgb[3], 255);
        assert!((rgb[4] as i32 - 127).abs() <= 1);
        assert!((rgb[5] as i32 - 127).abs() <= 1);
    }

    /// Build a synthetic JPEG byte sequence with optional APP1 EXIF orientation,
    /// SOF segment, and optional structural segments (`DQT`, `DHT`, `SOS`, `EOI`).
    fn make_synthetic_jpeg(
        orientation: Option<u16>,
        sof: u8,
        components: u8,
        include_dqt: bool,
        include_dht: bool,
        include_sos: bool,
        include_eoi: bool,
    ) -> Vec<u8> {
        let mut data = vec![0xFF, 0xD8]; // SOI
        if let Some(orient) = orientation {
            // APP1 EXIF with big-endian TIFF header + 1 IFD0 entry (tag 0x0112).
            let mut app1 = Vec::new();
            app1.extend_from_slice(b"Exif\0\0");
            app1.extend_from_slice(b"MM"); // big-endian
            app1.extend_from_slice(&0x002A_u16.to_be_bytes());
            app1.extend_from_slice(&8_u32.to_be_bytes()); // IFD0 at offset 8
            app1.extend_from_slice(&1_u16.to_be_bytes()); // 1 entry
            app1.extend_from_slice(&0x0112_u16.to_be_bytes()); // Orientation tag
            app1.extend_from_slice(&3_u16.to_be_bytes()); // SHORT
            app1.extend_from_slice(&1_u32.to_be_bytes()); // count = 1
            app1.extend_from_slice(&orient.to_be_bytes());
            app1.extend_from_slice(&0_u16.to_be_bytes());
            app1.extend_from_slice(&0_u32.to_be_bytes()); // next IFD = 0

            data.push(0xFF);
            data.push(0xE1);
            let len = (app1.len() + 2) as u16;
            data.extend_from_slice(&len.to_be_bytes());
            data.extend_from_slice(&app1);
        }
        if include_dqt {
            data.extend_from_slice(&[0xFF, 0xDB]);
            let dqt_len: u16 = 2 + 1 + 64;
            data.extend_from_slice(&dqt_len.to_be_bytes());
            data.push(0); // 8-bit table 0
            data.extend_from_slice(&[16u8; 64]);
        }
        // SOF segment: precision=8, height=100, width=200, components
        data.push(0xFF);
        data.push(sof);
        let sof_len = (8 + components as usize * 3) as u16;
        data.extend_from_slice(&sof_len.to_be_bytes());
        data.push(8); // precision
        data.extend_from_slice(&100_u16.to_be_bytes()); // height
        data.extend_from_slice(&200_u16.to_be_bytes()); // width
        data.push(components);
        for c in 0..components {
            data.push(c + 1);
            data.push(0x11);
            data.push(0);
        }
        if include_dht {
            data.extend_from_slice(&[0xFF, 0xC4]);
            let dht_len: u16 = 2 + 1 + 16 + 1;
            data.extend_from_slice(&dht_len.to_be_bytes());
            data.push(0); // DC table 0
            let mut counts = [0u8; 16];
            counts[0] = 1;
            data.extend_from_slice(&counts);
            data.push(0); // single symbol
        }
        if include_sos {
            data.extend_from_slice(&[0xFF, 0xDA]);
            let sos_len = (2 + 1 + 2 * components as usize + 3) as u16;
            data.extend_from_slice(&sos_len.to_be_bytes());
            data.push(components);
            for c in 0..components {
                data.push(c + 1);
                data.push(0x00);
            }
            data.extend_from_slice(&[0x00, 0x3F, 0x00]); // Ss, Se, Ah/Al
            // Non-empty entropy-coded scan bytes (including stuffed 0xFF 0x00).
            data.extend_from_slice(&[0x12, 0x34, 0xFF, 0x00, 0x56]);
        }
        if include_eoi {
            data.extend_from_slice(&[0xFF, 0xD9]); // EOI
        }
        data
    }

    #[test]
    fn test_jpeg_exif_parser_and_passthrough_rules() {
        let normal =
            parse_jpeg_header(&make_synthetic_jpeg(None, 0xC0, 3, true, true, true, true)).unwrap();
        assert_eq!(normal.width, 200);
        assert_eq!(normal.height, 100);
        assert_eq!(normal.orientation, 1);
        assert!(normal.is_passthrough_eligible());

        let rotated =
            parse_jpeg_header(&make_synthetic_jpeg(Some(6), 0xC0, 3, true, true, true, true))
                .unwrap();
        assert_eq!(rotated.orientation, 6);
        assert!(!rotated.is_passthrough_eligible());

        // Invalid orientations 0 and 9 normalize to 1 (no rotation, passthrough ok).
        let tag0 =
            parse_jpeg_header(&make_synthetic_jpeg(Some(0), 0xC2, 1, true, true, true, true))
                .unwrap();
        assert_eq!(tag0.orientation, 1);
        assert!(tag0.is_passthrough_eligible());

        let tag9 =
            parse_jpeg_header(&make_synthetic_jpeg(Some(9), 0xC0, 3, true, true, true, true))
                .unwrap();
        assert_eq!(tag9.orientation, 1);
        assert!(tag9.is_passthrough_eligible());

        // 4-component CMYK is not passthrough-eligible.
        let cmyk =
            parse_jpeg_header(&make_synthetic_jpeg(None, 0xC0, 4, true, true, true, true)).unwrap();
        assert!(!cmyk.is_passthrough_eligible());

        // Header-only (SOI+SOF+EOI, no DQT/DHT/SOS) must NOT be passthrough-eligible.
        let header_only =
            parse_jpeg_header(&make_synthetic_jpeg(None, 0xC0, 3, false, false, false, true))
                .unwrap();
        assert!(!header_only.is_passthrough_eligible());

        // Missing DQT, missing DHT, missing SOS, or missing trailing EOI -> NOT eligible.
        assert!(
            !parse_jpeg_header(&make_synthetic_jpeg(None, 0xC0, 3, false, true, true, true))
                .unwrap()
                .is_passthrough_eligible()
        );
        assert!(
            !parse_jpeg_header(&make_synthetic_jpeg(None, 0xC0, 3, true, false, true, true))
                .unwrap()
                .is_passthrough_eligible()
        );
        assert!(
            !parse_jpeg_header(&make_synthetic_jpeg(None, 0xC0, 3, true, true, false, true))
                .unwrap()
                .is_passthrough_eligible()
        );
        assert!(
            !parse_jpeg_header(&make_synthetic_jpeg(None, 0xC0, 3, true, true, true, false))
                .unwrap()
                .is_passthrough_eligible()
        );
    }

    #[test]
    fn test_truncated_and_header_only_jpeg_return_error_naming_file() {
        use image::{ImageFormat, Rgb, RgbImage};
        use std::io::Cursor;

        // Encode a genuine JPEG in memory using the image crate.
        let img = RgbImage::from_fn(64, 64, |x, y| {
            Rgb([(x * 4) as u8, (y * 4) as u8, ((x + y) * 2) as u8])
        });
        let mut full_jpeg = Vec::new();
        DynamicImage::ImageRgb8(img)
            .write_to(&mut Cursor::new(&mut full_jpeg), ImageFormat::Jpeg)
            .expect("encode valid jpeg");

        // Complete real JPEG must be passthrough-eligible.
        let parsed_full = parse_jpeg_header(&full_jpeg).expect("valid jpeg header");
        assert!(parsed_full.is_passthrough_eligible());

        // Truncate midway through the scan data (header + partial scan, no trailing EOI).
        let truncated_bytes = &full_jpeg[..full_jpeg.len().saturating_sub(20)];
        let parsed_trunc = parse_jpeg_header(truncated_bytes).expect("truncated jpeg header");
        assert!(!parsed_trunc.has_trailing_eoi);
        assert!(!parsed_trunc.is_passthrough_eligible());

        let tmp_dir = std::env::temp_dir();
        let trunc_path = tmp_dir.join("smartpdf_unit_truncated.jpg");
        let hdr_path = tmp_dir.join("smartpdf_unit_header_only.jpg");
        let out_path = tmp_dir.join("smartpdf_unit_should_not_exist.pdf");
        fs::write(&trunc_path, truncated_bytes).unwrap();
        fs::write(
            &hdr_path,
            make_synthetic_jpeg(None, 0xC0, 3, false, false, false, true),
        )
        .unwrap();

        let trunc_str = trunc_path.to_string_lossy().into_owned();
        let err_trunc = images_to_pdf_impl(
            &[trunc_str.clone()],
            &out_path.to_string_lossy(),
            150,
            "fit",
            0.0,
            "contain",
            None,
            None,
            "smartpdf 0.1.0",
        )
        .unwrap_err();
        assert!(
            err_trunc.contains("smartpdf_unit_truncated.jpg"),
            "expected truncated JPEG error to name file, got: {err_trunc}"
        );

        let hdr_str = hdr_path.to_string_lossy().into_owned();
        let err_hdr = images_to_pdf_impl(
            &[hdr_str.clone()],
            &out_path.to_string_lossy(),
            150,
            "fit",
            0.0,
            "contain",
            None,
            None,
            "smartpdf 0.1.0",
        )
        .unwrap_err();
        assert!(
            err_hdr.contains("smartpdf_unit_header_only.jpg"),
            "expected header-only JPEG error to name file, got: {err_hdr}"
        );

        let _ = fs::remove_file(&trunc_path);
        let _ = fs::remove_file(&hdr_path);
        let _ = fs::remove_file(&out_path);
    }

    /// Unique scratch directory per test (tests run in parallel threads).
    fn scratch_dir(name: &str) -> std::path::PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "smartpdf_rs_test_{}_{}",
            std::process::id(),
            name
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn run_impl(
        paths: &[String],
        output: &str,
        page_size: &str,
        margin_mm: f64,
        fit: &str,
    ) -> Result<usize, String> {
        images_to_pdf_impl(
            paths,
            output,
            150,
            page_size,
            margin_mm,
            fit,
            None,
            None,
            "smartpdf test",
        )
    }

    /// Build an APP1 EXIF payload with a single IFD0 entry.
    fn exif_payload(
        little_endian: bool,
        ifd0_offset: u32,
        entry: Option<(u16, u16, u32)>,
    ) -> Vec<u8> {
        let u16b = |v: u16| if little_endian { v.to_le_bytes() } else { v.to_be_bytes() };
        let u32b = |v: u32| if little_endian { v.to_le_bytes() } else { v.to_be_bytes() };
        let mut p = Vec::new();
        p.extend_from_slice(b"Exif\0\0");
        p.extend_from_slice(if little_endian { b"II" } else { b"MM" });
        p.extend_from_slice(&u16b(0x002A));
        p.extend_from_slice(&u32b(ifd0_offset));
        if let Some((tag, field_type, value)) = entry {
            p.extend_from_slice(&u16b(1));
            p.extend_from_slice(&u16b(tag));
            p.extend_from_slice(&u16b(field_type));
            p.extend_from_slice(&u32b(1));
            if field_type == 3 {
                p.extend_from_slice(&u16b(value as u16));
                p.extend_from_slice(&[0, 0]);
            } else {
                p.extend_from_slice(&u32b(value));
            }
            p.extend_from_slice(&u32b(0));
        }
        p
    }

    #[test]
    fn test_exif_parser_endianness_types_and_hostile_offsets() {
        let parse = |le: bool, ifd0: u32, entry: Option<(u16, u16, u32)>| {
            parse_exif_orientation_from_app1(&exif_payload(le, ifd0, entry))
        };
        // SHORT in both byte orders.
        assert_eq!(parse(true, 8, Some((0x0112, 3, 6))), Some(6));
        assert_eq!(parse(false, 8, Some((0x0112, 3, 8))), Some(8));
        // LONG is tolerated when it fits in u16; out-of-range LONG is ignored.
        assert_eq!(parse(true, 8, Some((0x0112, 4, 3))), Some(3));
        assert_eq!(parse(true, 8, Some((0x0112, 4, 70_000))), None);
        // Unexpected field type and unrelated tags yield None.
        assert_eq!(parse(true, 8, Some((0x0112, 7, 6))), None);
        assert_eq!(parse(true, 8, Some((0x010F, 3, 6))), None);
        // Hostile IFD offsets must not panic or overflow.
        assert_eq!(parse(true, u32::MAX, None), None);
        assert_eq!(parse(false, u32::MAX - 1, None), None);
        assert_eq!(parse(true, 1_000, None), None);
        // Entry count claims many entries but the payload is truncated.
        let mut truncated = exif_payload(true, 8, Some((0x010F, 3, 1)));
        truncated[14] = 0xFF;
        truncated[15] = 0xFF;
        assert_eq!(parse_exif_orientation_from_app1(&truncated), None);
        // Bad signature, bad byte order mark, bad TIFF magic, and short payloads.
        assert_eq!(parse_exif_orientation_from_app1(b"Exif\0\0II"), None);
        assert_eq!(parse_exif_orientation_from_app1(b"XMP\0\0\0II*\0\x08\0\0\0\0\0"), None);
        assert_eq!(parse_exif_orientation_from_app1(b"Exif\0\0XX*\0\x08\0\0\0\0\0"), None);
        assert_eq!(parse_exif_orientation_from_app1(b"Exif\0\0II+\0\x08\0\0\0\0\0"), None);
        assert_eq!(parse_exif_orientation_from_app1(&[]), None);
    }

    #[test]
    fn test_normalize_exif_orientation() {
        assert_eq!(normalize_exif_orientation(None), 1);
        assert_eq!(normalize_exif_orientation(Some(0)), 1);
        assert_eq!(normalize_exif_orientation(Some(9)), 1);
        assert_eq!(normalize_exif_orientation(Some(u16::MAX)), 1);
        for v in 1..=8 {
            assert_eq!(normalize_exif_orientation(Some(v)), v);
        }
    }

    #[test]
    fn test_apply_exif_orientation_dimensions_and_pixels() {
        // 2x1 image: left pixel red, right pixel blue.
        let mut base = image::RgbImage::new(2, 1);
        base.put_pixel(0, 0, image::Rgb([255, 0, 0]));
        base.put_pixel(1, 0, image::Rgb([0, 0, 255]));
        let img = DynamicImage::ImageRgb8(base);
        for orientation in 1..=8u16 {
            let out = apply_exif_orientation(img.clone(), orientation);
            let swapped = orientation >= 5;
            let expected = if swapped { (1, 2) } else { (2, 1) };
            assert_eq!((out.width(), out.height()), expected, "orientation {orientation}");
        }
        // Orientation 2 mirrors horizontally: blue moves to the left.
        let mirrored = apply_exif_orientation(img.clone(), 2).to_rgb8();
        assert_eq!(mirrored.get_pixel(0, 0).0, [0, 0, 255]);
        // Orientation 6 rotates 90 degrees clockwise: red ends up on top.
        let rotated = apply_exif_orientation(img, 6).to_rgb8();
        assert_eq!(rotated.get_pixel(0, 0).0, [255, 0, 0]);
        assert_eq!(rotated.get_pixel(0, 1).0, [0, 0, 255]);
    }

    #[test]
    fn test_composite_fast_path_matches_rgba_path_for_opaque_images() {
        let rgb = image::RgbImage::from_fn(5, 3, |x, y| {
            image::Rgb([(x * 40) as u8, (y * 70) as u8, 9])
        });
        let (w, h, data) = composite_onto_white_rgb8(&DynamicImage::ImageRgb8(rgb.clone()));
        assert_eq!((w, h), (5, 3));
        assert_eq!(data, rgb.into_raw());

        // 16-bit grayscale is scaled down to 8-bit, not clipped.
        let gray16 = image::ImageBuffer::<image::Luma<u16>, Vec<u16>>::from_pixel(
            2,
            2,
            image::Luma([32_896u16]),
        );
        let (_, _, gdata) = composite_onto_white_rgb8(&DynamicImage::ImageLuma16(gray16));
        assert!(gdata.iter().all(|&v| v == 128), "got {gdata:?}");

        // Fully opaque RGBA still goes through compositing and is unchanged.
        let rgba = RgbaImage::from_pixel(1, 1, Rgba([10, 20, 30, 255]));
        let (_, _, adata) = composite_onto_white_rgb8(&DynamicImage::ImageRgba8(rgba));
        assert_eq!(adata, vec![10, 20, 30]);
    }

    #[test]
    fn test_pdf_text_string_encoding() {
        match pdf_text_string("Plain (title) \\ ok") {
            Object::String(bytes, StringFormat::Literal) => {
                assert_eq!(bytes, b"Plain (title) \\ ok")
            }
            other => panic!("unexpected {other:?}"),
        }
        match pdf_text_string("Caf\u{e9} \u{1F600}") {
            Object::String(bytes, _) => {
                assert_eq!(&bytes[..2], &[0xFE, 0xFF]);
                let units: Vec<u16> = bytes[2..]
                    .chunks(2)
                    .map(|c| u16::from_be_bytes([c[0], c[1]]))
                    .collect();
                assert_eq!(String::from_utf16(&units).unwrap(), "Caf\u{e9} \u{1F600}");
            }
            other => panic!("unexpected {other:?}"),
        }
    }

    #[test]
    fn test_page_size_and_fit_mode_parsing() {
        assert_eq!(PageSize::parse("A4"), Ok(PageSize::A4));
        assert_eq!(PageSize::parse("Letter"), Ok(PageSize::Letter));
        assert_eq!(PageSize::parse("fit"), Ok(PageSize::Fit));
        assert!(PageSize::parse("legal").unwrap_err().contains("legal"));
        assert_eq!(FitMode::parse("COVER"), Ok(FitMode::Cover));
        assert!(FitMode::parse("fill").unwrap_err().contains("fill"));
        assert_eq!(PageSize::Fit.fixed_dimensions_pt(), None);
    }

    #[test]
    fn test_images_to_pdf_impl_argument_validation() {
        let dir = scratch_dir("validation");
        let out = dir.join("out.pdf").to_string_lossy().into_owned();
        let img = dir.join("a.png");
        image::RgbImage::from_pixel(4, 4, image::Rgb([1, 2, 3])).save(&img).unwrap();
        let paths = vec![img.to_string_lossy().into_owned()];

        assert!(run_impl(&[], &out, "fit", 0.0, "contain").unwrap_err().contains("no input"));
        let dpi_err =
            images_to_pdf_impl(&paths, &out, 0, "fit", 0.0, "contain", None, None, "p")
                .unwrap_err();
        assert!(dpi_err.contains("dpi"));
        for bad in [f64::NAN, f64::INFINITY, -0.5] {
            assert!(run_impl(&paths, &out, "fit", bad, "contain").unwrap_err().contains("margin"));
        }
        assert!(run_impl(&paths, &out, "a4", 200.0, "contain").unwrap_err().contains("too large"));
        assert!(run_impl(&paths, &out, "legal", 0.0, "contain").is_err());
        assert!(run_impl(&paths, &out, "a4", 0.0, "fill").is_err());
        assert!(!Path::new(&out).exists(), "no output may be written on validation errors");
        // Large margins are fine on --page-size fit.
        assert_eq!(run_impl(&paths, &out, "fit", 200.0, "contain"), Ok(1));
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_first_failing_file_in_input_order_is_reported() {
        let dir = scratch_dir("order");
        let good = dir.join("good.png");
        image::RgbImage::from_pixel(2, 2, image::Rgb([0, 0, 0])).save(&good).unwrap();
        let first_bad = dir.join("first_missing.png").to_string_lossy().into_owned();
        let second_bad = dir.join("second_corrupt.png");
        fs::write(&second_bad, b"not an image").unwrap();
        let out = dir.join("out.pdf").to_string_lossy().into_owned();
        for _ in 0..5 {
            let err = run_impl(
                &[
                    good.to_string_lossy().into_owned(),
                    first_bad.clone(),
                    second_bad.to_string_lossy().into_owned(),
                ],
                &out,
                "fit",
                0.0,
                "contain",
            )
            .unwrap_err();
            assert!(err.contains("first_missing.png"), "got: {err}");
        }
        assert!(!Path::new(&out).exists());
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_end_to_end_passthrough_flate_and_geometry() {
        use image::{ImageFormat, Rgb, RgbImage};
        use std::io::Cursor;

        let dir = scratch_dir("e2e");
        // Real baseline JPEG -> /DCTDecode passthrough (bytes embedded verbatim).
        let jpg = dir.join("photo.JPG");
        let mut jpeg_bytes = Vec::new();
        DynamicImage::ImageRgb8(RgbImage::from_pixel(300, 150, Rgb([20, 90, 200])))
            .write_to(&mut Cursor::new(&mut jpeg_bytes), ImageFormat::Jpeg)
            .unwrap();
        fs::write(&jpg, &jpeg_bytes).unwrap();
        // RGBA PNG with transparency -> /FlateDecode composited on white.
        let png = dir.join("alpha.png");
        RgbaImage::from_pixel(150, 75, Rgba([0, 0, 0, 0])).save(&png).unwrap();
        // Same JPEG bytes plus junk after EOI -> decoded fallback, not passthrough.
        let padded = dir.join("padded.jpeg");
        let mut padded_bytes = jpeg_bytes.clone();
        padded_bytes.extend_from_slice(b"TRAILER");
        fs::write(&padded, &padded_bytes).unwrap();

        let out = dir.join("out.pdf");
        let paths: Vec<String> = [&jpg, &png, &padded]
            .iter()
            .map(|p| p.to_string_lossy().into_owned())
            .collect();
        let pages = images_to_pdf_impl(
            &paths,
            &out.to_string_lossy(),
            150,
            "fit",
            0.0,
            "contain",
            Some("T (1)"),
            Some("Ann\u{e9}"),
            "smartpdf test",
        )
        .unwrap();
        assert_eq!(pages, 3);

        let doc = Document::load(&out).expect("output must be a parseable PDF");
        let page_ids: Vec<_> = doc.get_pages().into_values().collect();
        assert_eq!(page_ids.len(), 3);

        let mut filters = Vec::new();
        for page_id in &page_ids {
            let page = doc.get_dictionary(*page_id).unwrap();
            let media_box = page.get(b"MediaBox").unwrap().as_array().unwrap();
            let w = media_box[2].as_float().unwrap();
            assert!(w > 0.0);
            let res_id = page.get(b"Resources").unwrap().as_reference().unwrap();
            let res = doc.get_dictionary(res_id).unwrap();
            let xobjects = res.get(b"XObject").unwrap().as_dict().unwrap();
            let im_id = xobjects.get(b"Im0").unwrap().as_reference().unwrap();
            let stream = doc.get_object(im_id).unwrap().as_stream().unwrap();
            let filter = stream.dict.get(b"Filter").unwrap().as_name().unwrap().to_vec();
            if filter == b"DCTDecode" {
                assert_eq!(stream.content, jpeg_bytes, "passthrough must embed bytes verbatim");
            }
            filters.push(filter);
        }
        assert_eq!(filters[0], b"DCTDecode");
        assert_eq!(filters[1], b"FlateDecode");
        assert_eq!(filters[2], b"FlateDecode");

        // 300 px at 150 DPI -> 144 pt wide page under --page-size fit.
        let first = doc.get_dictionary(page_ids[0]).unwrap();
        let mb = first.get(b"MediaBox").unwrap().as_array().unwrap();
        assert!((mb[2].as_float().unwrap() - 144.0).abs() < 0.01);
        assert!((mb[3].as_float().unwrap() - 72.0).abs() < 0.01);

        let info_id = doc.trailer.get(b"Info").unwrap().as_reference().unwrap();
        let info = doc.get_dictionary(info_id).unwrap();
        assert_eq!(info.get(b"Title").unwrap().as_str().unwrap(), b"T (1)");
        assert_eq!(&info.get(b"Author").unwrap().as_str().unwrap()[..2], &[0xFE, 0xFF]);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_parse_jpeg_header_structural_edge_cases() {
        // Not a JPEG at all / too short.
        assert!(parse_jpeg_header(b"\x89PNG\r\n\x1a\n").is_none());
        assert!(parse_jpeg_header(&[0xFF, 0xD8]).is_none());

        // Trailing bytes after EOI: still complete (has_eoi) but not passthrough.
        let mut trailing = make_synthetic_jpeg(None, 0xC0, 3, true, true, true, true);
        trailing.extend_from_slice(&[0x00, 0x00]);
        let info = parse_jpeg_header(&trailing).unwrap();
        assert!(info.has_eoi);
        assert!(!info.has_trailing_eoi);
        assert!(!info.is_passthrough_eligible());

        // Restart markers inside the entropy-coded scan are allowed.
        let mut with_rst = make_synthetic_jpeg(None, 0xC0, 3, true, true, true, false);
        with_rst.extend_from_slice(&[0xFF, 0xD0, 0x11, 0xFF, 0xD9]);
        assert!(parse_jpeg_header(&with_rst).unwrap().is_passthrough_eligible());

        // A nested SOI in the marker stream is malformed.
        let mut nested = vec![0xFF, 0xD8, 0xFF, 0xD8];
        nested.extend_from_slice(&make_synthetic_jpeg(None, 0xC0, 3, true, true, true, true)[2..]);
        assert!(parse_jpeg_header(&nested).is_none());

        // 12-bit precision and lossless SOF3 are never passed through.
        let mut twelve_bit = make_synthetic_jpeg(None, 0xC0, 3, true, true, true, true);
        let sof_pos = twelve_bit.windows(2).position(|w| w == [0xFF, 0xC0]).unwrap();
        twelve_bit[sof_pos + 4] = 12;
        assert!(!parse_jpeg_header(&twelve_bit).unwrap().is_passthrough_eligible());
        assert!(!parse_jpeg_header(&make_synthetic_jpeg(None, 0xC3, 3, true, true, true, true))
            .unwrap()
            .is_passthrough_eligible());

        // SOF segment whose length disagrees with its component count is malformed.
        let mut bad_sof = make_synthetic_jpeg(None, 0xC0, 3, true, true, true, true);
        bad_sof[sof_pos + 9] = 4; // components byte claims 4 but only 3 are present
        assert!(parse_jpeg_header(&bad_sof).is_none());
    }

    #[test]
    fn test_missing_file_error_names_file() {
        let missing = "definitely_missing_smartpdf_image_12345.png".to_string();
        let err = images_to_pdf_impl(
            &[missing.clone()],
            "should_not_be_created.pdf",
            150,
            "fit",
            0.0,
            "contain",
            None,
            None,
            "smartpdf 0.1.0",
        )
        .unwrap_err();
        assert!(
            err.contains(&missing),
            "expected error to mention failing file '{missing}', got: {err}"
        );
    }
}
