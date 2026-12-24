//! Drawing with GDI+, the same calls as the Python version, so both look the same.

use std::cell::RefCell;
use std::collections::HashMap;
use std::ffi::c_void;
use std::ptr::null_mut;

use windows::core::PCWSTR;
use windows::Win32::Foundation::{COLORREF, HANDLE, HWND, POINT, SIZE};
use windows::Win32::Graphics::Gdi::*;
use windows::Win32::Graphics::GdiPlus::*;
use windows::Win32::UI::WindowsAndMessaging::{UpdateLayeredWindow, ULW_ALPHA};

use crate::win::{hw, wide, Wnd};

pub const PIXEL_PARGB: i32 = 0x000E200B;

/// Start GDI+ for this process. Call once, before anything is drawn.
pub fn start() {
    let input = GdiplusStartupInput { GdiplusVersion: 1, ..Default::default() };
    let mut token = 0usize;
    unsafe {
        GdiplusStartup(&mut token, &input, null_mut());
    }
}

unsafe fn setup(g: *mut GpGraphics) {
    GdipSetSmoothingMode(g, SmoothingMode(4)); // anti-alias
    GdipSetPixelOffsetMode(g, PixelOffsetMode(4)); // half
    GdipSetInterpolationMode(g, InterpolationMode(7)); // high quality bicubic
    GdipSetTextRenderingHint(g, TextRenderingHint(4)); // anti-alias (works on transparent surfaces)
}

// ------------------------------------------------------------------------------------------------ fonts

#[derive(Clone, Copy, PartialEq, Eq, Hash)]
pub enum Face {
    Ui,
    Icon,
}

#[derive(Default)]
struct Fonts {
    families: HashMap<Face, usize>,
    fonts: HashMap<(Face, i32, bool), usize>,
    formats: HashMap<(i32, i32, bool), usize>,
}

thread_local! {
    static FONTS: RefCell<Fonts> = RefCell::new(Fonts::default());
}

#[derive(Clone, Copy)]
pub struct Font(*mut GpFont);

/// A font by size in pixels. Fonts are kept for the life of the program; the dock uses about a dozen.
pub fn font(face: Face, px: f32) -> Font {
    font_weight(face, px, false)
}

pub fn font_weight(face: Face, px: f32, bold: bool) -> Font {
    FONTS.with_borrow_mut(|f| unsafe {
        let half = (px * 2.0).round_ties_even() as i32;
        if let Some(&p) = f.fonts.get(&(face, half, bold)) {
            return Font(p as *mut GpFont);
        }
        let family = *f.families.entry(face).or_insert_with(|| {
            let names: &[&str] = match face {
                Face::Icon => &["Segoe Fluent Icons", "Segoe MDL2 Assets"],
                Face::Ui => &["Segoe UI Variable Text", "Segoe UI"],
            };
            for n in names {
                let w = wide(n);
                let mut p: *mut GpFontFamily = null_mut();
                if GdipCreateFontFamilyFromName(PCWSTR(w.as_ptr()), null_mut(), &mut p) == Ok && !p.is_null() {
                    return p as usize;
                }
            }
            0
        });
        let mut p: *mut GpFont = null_mut();
        GdipCreateFont(family as *const GpFontFamily, half as f32 / 2.0, bold as i32, UnitPixel, &mut p);
        f.fonts.insert((face, half, bold), p as usize);
        Font(p)
    })
}

/// Horizontal and vertical alignment, 0 near, 1 centre, 2 far.
fn format(align: i32, valign: i32, clip: bool) -> *mut GpStringFormat {
    FONTS.with_borrow_mut(|f| unsafe {
        *f.formats.entry((align, valign, clip)).or_insert_with(|| {
            let mut p: *mut GpStringFormat = null_mut();
            GdipCreateStringFormat(0x1000 | if clip { 0 } else { 0x4000 }, 0, &mut p); // no-wrap (+ no-clip)
            GdipSetStringFormatAlign(p, StringAlignment(align));
            GdipSetStringFormatLineAlign(p, StringAlignment(valign));
            GdipSetStringFormatTrimming(p, StringTrimming(3)); // ellipsis
            p as usize
        }) as *mut GpStringFormat
    })
}

// ------------------------------------------------------------------------------------------------ pictures

/// A picture. GDI+ goes on reading the pixels it was made from, so the picture owns them: they can't be freed
/// before it is. (In the Python version they once were, and drawing AnyDesk's icon crashed.)
pub struct Img {
    bmp: *mut GpBitmap,
    pub w: i32,
    pub h: i32,
    _pixels: Option<Box<[u8]>>,
}

impl Img {
    /// From premultiplied BGRA pixels, top row first.
    pub fn from_pixels(pixels: Vec<u8>, w: i32, h: i32) -> Option<Img> {
        if w <= 0 || h <= 0 || pixels.len() < (w * h * 4) as usize {
            return None;
        }
        let pixels = pixels.into_boxed_slice();
        let mut bmp: *mut GpBitmap = null_mut();
        let s = unsafe { GdipCreateBitmapFromScan0(w, h, w * 4, PIXEL_PARGB, Some(pixels.as_ptr()), &mut bmp) };
        (s == Ok && !bmp.is_null()).then_some(Img { bmp, w, h, _pixels: Some(pixels) })
    }

    /// A blank square drawn by `draw`.
    pub fn drawn(size: i32, draw: impl FnOnce(&Canvas)) -> Img {
        unsafe {
            let (bmp, g) = blank(size, size);
            draw(&Canvas { g });
            GdipDeleteGraphics(g);
            Img { bmp, w: size, h: size, _pixels: None }
        }
    }
}

impl Drop for Img {
    fn drop(&mut self) {
        unsafe {
            GdipDisposeImage(self.bmp as *mut GpImage);
        }
    }
}

unsafe fn blank(w: i32, h: i32) -> (*mut GpBitmap, *mut GpGraphics) {
    let (mut bmp, mut g) = (null_mut(), null_mut());
    GdipCreateBitmapFromScan0(w, h, 0, PIXEL_PARGB, None, &mut bmp);
    GdipGetImageGraphicsContext(bmp as *mut GpImage, &mut g);
    setup(g);
    (bmp, g)
}

// ------------------------------------------------------------------------------------------------ canvas

pub struct Canvas {
    g: *mut GpGraphics,
}

struct Path(*mut GpPath);

impl Path {
    fn new() -> Path {
        let mut p = null_mut();
        unsafe { GdipCreatePath(FillModeAlternate, &mut p) };
        Path(p)
    }

    fn rrect(self, x: f32, y: f32, w: f32, h: f32, r: f32) -> Path {
        let d = r.min(w / 2.0).min(h / 2.0).max(0.1) * 2.0;
        unsafe {
            GdipStartPathFigure(self.0);
            GdipAddPathArc(self.0, x, y, d, d, 180.0, 90.0);
            GdipAddPathArc(self.0, x + w - d, y, d, d, 270.0, 90.0);
            GdipAddPathArc(self.0, x + w - d, y + h - d, d, d, 0.0, 90.0);
            GdipAddPathArc(self.0, x, y + h - d, d, d, 90.0, 90.0);
            GdipClosePathFigure(self.0);
        }
        self
    }
}

impl Drop for Path {
    fn drop(&mut self) {
        unsafe {
            GdipDeletePath(self.0);
        }
    }
}

struct Brush(*mut GpBrush);

impl Brush {
    fn solid(color: u32) -> Brush {
        let mut b: *mut GpSolidFill = null_mut();
        unsafe { GdipCreateSolidFill(color, &mut b) };
        Brush(b as *mut GpBrush)
    }

    fn gradient(p1: (f32, f32), p2: (f32, f32), c1: u32, c2: u32) -> Brush {
        let mut b: *mut GpLineGradient = null_mut();
        let (a, z) = (PointF { X: p1.0, Y: p1.1 }, PointF { X: p2.0, Y: p2.1 });
        unsafe { GdipCreateLineBrush(&a, &z, c1, c2, WrapModeTileFlipXY, &mut b) };
        Brush(b as *mut GpBrush)
    }
}

impl Drop for Brush {
    fn drop(&mut self) {
        unsafe {
            GdipDeleteBrush(self.0);
        }
    }
}

struct Pen(*mut GpPen);

impl Pen {
    fn solid(color: u32, width: f32) -> Pen {
        let mut p = null_mut();
        unsafe { GdipCreatePen1(color, width, UnitPixel, &mut p) };
        Pen(p)
    }

    fn brush(b: &Brush, width: f32) -> Pen {
        let mut p = null_mut();
        unsafe { GdipCreatePen2(b.0, width, UnitPixel, &mut p) };
        Pen(p)
    }
}

impl Drop for Pen {
    fn drop(&mut self) {
        unsafe {
            GdipDeletePen(self.0);
        }
    }
}

impl Canvas {
    pub fn clear(&self) {
        unsafe {
            GdipGraphicsClear(self.g, 0);
        }
    }

    pub fn fill_rrect(&self, x: f32, y: f32, w: f32, h: f32, r: f32, color: u32) {
        if w <= 0.0 || h <= 0.0 || color >> 24 == 0 {
            return;
        }
        let (p, b) = (Path::new().rrect(x, y, w, h, r), Brush::solid(color));
        unsafe {
            GdipFillPath(self.g, b.0, p.0);
        }
    }

    /// Top to bottom, or between the two given points.
    pub fn fill_rrect_gradient(&self, x: f32, y: f32, w: f32, h: f32, r: f32, c1: u32, c2: u32, line: Option<[f32; 4]>) {
        if w <= 0.0 || h <= 0.0 {
            return;
        }
        let [x1, y1, x2, y2] = line.unwrap_or([x, y, x, y + h]);
        let p = Path::new().rrect(x, y, w, h, r);
        let b = Brush::gradient((x1, y1 - 0.5), (x2, y2 + 0.5), c1, c2);
        unsafe {
            GdipFillPath(self.g, b.0, p.0);
        }
    }

    pub fn stroke_rrect(&self, x: f32, y: f32, w: f32, h: f32, r: f32, color: u32, width: f32) {
        if w <= 0.0 || h <= 0.0 || color >> 24 == 0 {
            return;
        }
        let (p, pen) = (Path::new().rrect(x, y, w, h, r), Pen::solid(color, width));
        unsafe {
            GdipDrawPath(self.g, pen.0, p.0);
        }
    }

    pub fn stroke_rrect_gradient(&self, x: f32, y: f32, w: f32, h: f32, r: f32, top: u32, bottom: u32, width: f32) {
        if w <= 0.0 || h <= 0.0 {
            return;
        }
        let p = Path::new().rrect(x, y, w, h, r);
        let b = Brush::gradient((x, y - 1.0), (x, y + h + 1.0), top, bottom);
        let pen = Pen::brush(&b, width);
        unsafe {
            GdipDrawPath(self.g, pen.0, p.0);
        }
    }

    pub fn clip_rrect(&self, x: f32, y: f32, w: f32, h: f32, r: f32) {
        let p = Path::new().rrect(x, y, w, h, r);
        unsafe {
            GdipSetClipPath(self.g, p.0, CombineModeReplace);
        }
    }

    pub fn reset_clip(&self) {
        unsafe {
            GdipResetClip(self.g);
        }
    }

    /// Soft shadow around a rounded rectangle, drawn only outside it.
    pub fn ring_shadow(&self, x: f32, y: f32, w: f32, h: f32, r: f32, s: f32, strength: f32, dark: bool) {
        const STEPS: i32 = 7;
        for i in (1..=STEPS).rev() {
            let spread = i as f32 * 1.6 * s;
            let base = if dark { 16.0 } else { 11.0 };
            let a = (base * strength * (1.0 - (i - 1) as f32 / STEPS as f32) + 2.0) as u32;
            // alternate fill: outer minus inner
            let p = Path::new().rrect(x - spread, y - spread + 1.5 * s, w + 2.0 * spread, h + 2.0 * spread, r + spread).rrect(x, y, w, h, r);
            let b = Brush::solid(a << 24);
            unsafe {
                GdipFillPath(self.g, b.0, p.0);
            }
        }
    }

    pub fn fill_ellipse(&self, x: f32, y: f32, w: f32, h: f32, color: u32) {
        let b = Brush::solid(color);
        unsafe {
            GdipFillEllipse(self.g, b.0, x, y, w, h);
        }
    }

    pub fn line(&self, x1: f32, y1: f32, x2: f32, y2: f32, color: u32, width: f32) {
        let pen = Pen::solid(color, width);
        unsafe {
            GdipDrawLine(self.g, pen.0, x1, y1, x2, y2);
        }
    }

    /// Text in a box, centred both ways.
    pub fn text(&self, s: &str, f: Font, color: u32, x: f32, y: f32, w: f32, h: f32) {
        self.text_at(s, f, color, x, y, w, h, 1, 1, false);
    }

    /// Text in a box. align and valign: 0 near, 1 centre, 2 far. clip: cut to the box, with an ellipsis.
    #[allow(clippy::too_many_arguments)]
    pub fn text_at(&self, s: &str, f: Font, color: u32, x: f32, y: f32, w: f32, h: f32, align: i32, valign: i32, clip: bool) {
        if s.is_empty() {
            return;
        }
        let t: Vec<u16> = s.encode_utf16().collect();
        let b = Brush::solid(color);
        let rc = RectF { X: x, Y: y, Width: w, Height: h };
        unsafe {
            GdipDrawString(self.g, PCWSTR(t.as_ptr()), t.len() as i32, f.0, &rc, format(align, valign, clip), b.0);
        }
    }

    fn measure(&self, s: &str, f: Font) -> (f32, f32) {
        if s.is_empty() {
            return (0.0, 0.0);
        }
        let t: Vec<u16> = s.encode_utf16().collect();
        let room = RectF { X: 0.0, Y: 0.0, Width: 10000.0, Height: 1000.0 };
        let mut b = RectF::default();
        unsafe {
            GdipMeasureString(self.g, PCWSTR(t.as_ptr()), t.len() as i32, f.0, &room, format(0, 0, false), &mut b, null_mut(), null_mut());
        }
        (b.Width, b.Height)
    }

    pub fn image(&self, img: &Img, x: f32, y: f32, w: f32, h: f32) {
        unsafe {
            GdipDrawImageRect(self.g, img.bmp as *mut GpImage, x, y, w, h);
        }
    }

    pub fn image_faded(&self, img: &Img, x: f32, y: f32, w: f32, h: f32, opacity: f32) {
        if opacity >= 0.999 {
            return self.image(img, x, y, w, h);
        }
        let mut m = ColorMatrix { m: [0.0; 25] };
        for i in [0, 6, 12, 24] {
            m.m[i] = 1.0;
        }
        m.m[18] = opacity.max(0.0);
        unsafe {
            let mut a: *mut GpImageAttributes = null_mut();
            GdipCreateImageAttributes(&mut a);
            GdipSetImageAttributesColorMatrix(a, ColorAdjustType(0), true, &m, std::ptr::null(), ColorMatrixFlags(0));
            GdipDrawImageRectRect(self.g, img.bmp as *mut GpImage, x, y, w, h, 0.0, 0.0, img.w as f32, img.h as f32, UnitPixel, a, 0, null_mut());
            GdipDisposeImageAttributes(a);
        }
    }
}

/// Size of a piece of text.
pub fn measure(s: &str, f: Font) -> (f32, f32) {
    thread_local! {
        static M: Canvas = Canvas { g: unsafe { blank(4, 4).1 } };
    }
    M.with(|c| c.measure(s, f))
}

// ------------------------------------------------------------------------------------------------ surfaces

/// A 32-bit premultiplied picture that GDI+ draws into and UpdateLayeredWindow shows.
pub struct Surface {
    pub w: i32,
    pub h: i32,
    dc: HDC,
    dib: HBITMAP,
    old: HGDIOBJ,
    bmp: *mut GpBitmap,
    pub c: Canvas,
}

impl Surface {
    pub fn new(w: i32, h: i32) -> Surface {
        let (w, h) = (w.max(1), h.max(1));
        unsafe {
            let dc = CreateCompatibleDC(HDC::default());
            let mut bits: *mut c_void = null_mut();
            let dib = CreateDIBSection(dc, &top_down(w, h), DIB_RGB_COLORS, &mut bits, HANDLE::default(), 0).unwrap_or_default();
            let old = SelectObject(dc, dib);
            let (mut bmp, mut g) = (null_mut(), null_mut());
            GdipCreateBitmapFromScan0(w, h, w * 4, PIXEL_PARGB, Some(bits as *const u8), &mut bmp);
            GdipGetImageGraphicsContext(bmp as *mut GpImage, &mut g);
            setup(g);
            Surface { w, h, dc, dib, old, bmp, c: Canvas { g } }
        }
    }

    pub fn present(&self, h: Wnd, x: i32, y: i32) {
        let blend = BLENDFUNCTION { BlendOp: AC_SRC_OVER as u8, BlendFlags: 0, SourceConstantAlpha: 255, AlphaFormat: AC_SRC_ALPHA as u8 };
        unsafe {
            GdipFlush(self.c.g, FlushIntentionSync);
            let _ = GdiFlush();
            let _ = UpdateLayeredWindow(
                hw(h),
                HDC::default(),
                Some(&POINT { x, y }),
                Some(&SIZE { cx: self.w, cy: self.h }),
                self.dc,
                Some(&POINT::default()),
                COLORREF(0),
                Some(&blend),
                ULW_ALPHA,
            );
        }
    }
}

impl Drop for Surface {
    fn drop(&mut self) {
        unsafe {
            GdipDeleteGraphics(self.c.g);
            GdipDisposeImage(self.bmp as *mut GpImage);
            SelectObject(self.dc, self.old);
            let _ = DeleteObject(self.dib);
            let _ = DeleteDC(self.dc);
        }
    }
}

pub fn top_down(w: i32, h: i32) -> BITMAPINFO {
    BITMAPINFO {
        bmiHeader: BITMAPINFOHEADER {
            biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
            biWidth: w,
            biHeight: -h,
            biPlanes: 1,
            biBitCount: 32,
            ..Default::default()
        },
        ..Default::default()
    }
}

/// Average brightness (0..1) of strips of the screen; adapts the glass tint to what's behind the dock.
pub fn sample_luma(rects: &[(i32, i32, i32, i32)]) -> Option<f32> {
    let (mut sum, mut count) = (0.0f64, 0i64);
    unsafe {
        let screen = GetDC(HWND::default());
        for &(x, y, w, h) in rects {
            if w <= 0 || h <= 0 {
                continue;
            }
            let mem = CreateCompatibleDC(screen);
            let bmp = CreateCompatibleBitmap(screen, w, h);
            let old = SelectObject(mem, bmp);
            let _ = BitBlt(mem, 0, 0, w, h, screen, x, y, SRCCOPY);
            let mut b = vec![0u8; (w * h * 4) as usize];
            GetDIBits(mem, bmp, 0, h as u32, Some(b.as_mut_ptr() as *mut c_void), &mut top_down(w, h), DIB_RGB_COLORS);
            SelectObject(mem, old);
            let _ = DeleteObject(bmp);
            let _ = DeleteDC(mem);
            let (mut bl, mut gr, mut re) = (0u64, 0u64, 0u64);
            for p in b.chunks_exact(4) {
                bl += p[0] as u64;
                gr += p[1] as u64;
                re += p[2] as u64;
            }
            sum += (0.0722 * bl as f64 + 0.7152 * gr as f64 + 0.2126 * re as f64) / 255.0;
            count += (w * h) as i64;
        }
        ReleaseDC(HWND::default(), screen);
    }
    (count > 0).then(|| (sum / count as f64) as f32)
}
