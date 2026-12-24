//! Puts the icon, the version details (Task Manager and Windows' start-up list show them) and the Windows manifest into the
//! exe. The usual tools for that (rc.exe, windres) don't come with Rust, so this writes the resource object file itself.

use std::{env, fs, path::Path};

const RT_ICON: u32 = 3;
const RT_GROUP_ICON: u32 = 14;
const RT_VERSION: u32 = 16;
const RT_MANIFEST: u32 = 24;
const ENGLISH_US: u32 = 0x409;

/// Windows 10 and 11 features, sharp on every display scale, and today's style for message boxes.
const MANIFEST: &str = r#"<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
  <trustInfo xmlns="urn:schemas-microsoft-com:asm.v3">
    <security><requestedPrivileges><requestedExecutionLevel level="asInvoker" uiAccess="false"/></requestedPrivileges></security>
  </trustInfo>
  <compatibility xmlns="urn:schemas-microsoft-com:compatibility.v1">
    <application><supportedOS Id="{8e0f7a12-bfb3-4fe8-b9a5-48fd50a15a9a}"/></application>
  </compatibility>
  <application xmlns="urn:schemas-microsoft-com:asm.v3">
    <windowsSettings>
      <dpiAware xmlns="http://schemas.microsoft.com/SMI/2005/WindowsSettings">true/pm</dpiAware>
      <dpiAwareness xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">PerMonitorV2</dpiAwareness>
    </windowsSettings>
  </application>
  <dependency><dependentAssembly>
    <assemblyIdentity type="win32" name="Microsoft.Windows.Common-Controls" version="6.0.0.0" processorArchitecture="*"
      publicKeyToken="6595b64144ccf1df" language="*"/>
  </dependentAssembly></dependency>
</assembly>
"#;

fn u16s(out: &mut Vec<u8>, v: &[u16]) {
    v.iter().for_each(|v| out.extend(v.to_le_bytes()));
}

fn u32s(out: &mut Vec<u8>, v: &[u32]) {
    v.iter().for_each(|v| out.extend(v.to_le_bytes()));
}

fn align(out: &mut Vec<u8>) {
    while out.len() % 4 != 0 {
        out.push(0);
    }
}

struct Resource {
    kind: u32,
    id: u32,
    data: Vec<u8>,
}

/// An .ico file as resources: each picture by itself, and a directory of them.
fn icon(ico: &[u8]) -> Vec<Resource> {
    let word = |at: usize| u16::from_le_bytes([ico[at], ico[at + 1]]);
    let long = |at: usize| u32::from_le_bytes(ico[at..at + 4].try_into().unwrap()) as usize;
    let n = word(4) as usize;
    let mut out = Vec::new();
    let mut group = ico[..6].to_vec();
    for i in 0..n {
        let e = 6 + 16 * i;
        let (size, at) = (long(e + 8), long(e + 12));
        group.extend(&ico[e..e + 12]);
        u16s(&mut group, &[i as u16 + 1]);
        out.push(Resource { kind: RT_ICON, id: i as u32 + 1, data: ico[at..at + size].to_vec() });
    }
    out.push(Resource { kind: RT_GROUP_ICON, id: 1, data: group });
    out
}

/// One block of a version resource: its length, its value's length, whether that's text, its name, its value, its children.
fn block(name: &str, text: bool, value: &[u8], children: &[Vec<u8>]) -> Vec<u8> {
    let mut b = Vec::new();
    let value_len = if text { value.len() / 2 } else { value.len() };
    u16s(&mut b, &[0, value_len as u16, text as u16]);
    u16s(&mut b, &name.encode_utf16().chain([0]).collect::<Vec<_>>());
    align(&mut b);
    b.extend(value);
    for c in children {
        align(&mut b);
        b.extend(c);
    }
    let len = (b.len() as u16).to_le_bytes();
    b[..2].copy_from_slice(&len);
    b
}

fn version() -> Vec<u8> {
    let part = |k: &str| env::var(k).unwrap().parse::<u32>().unwrap();
    let (major, minor, patch) = (part("CARGO_PKG_VERSION_MAJOR"), part("CARGO_PKG_VERSION_MINOR"), part("CARGO_PKG_VERSION_PATCH"));
    let number = [major << 16 | minor, patch << 16];
    let mut fixed = Vec::new();
    u32s(&mut fixed, &[0xFEEF04BD, 0x10000, number[0], number[1], number[0], number[1], 0x3F, 0, 0x40004, 1, 0, 0, 0]);
    let text = |k: &str, v: &str| {
        let mut b = Vec::new();
        u16s(&mut b, &v.encode_utf16().chain([0]).collect::<Vec<_>>());
        block(k, true, &b, &[])
    };
    let v = format!("{major}.{minor}.{patch}");
    let strings = [
        text("FileDescription", "GlassDock"),
        text("FileVersion", &v),
        text("InternalName", "GlassDock"),
        text("OriginalFilename", "GlassDock.exe"),
        text("ProductName", "GlassDock"),
        text("ProductVersion", &v),
    ];
    let table = block("040904b0", true, &[], &strings);
    let mut language = Vec::new();
    u16s(&mut language, &[0x409, 0x4B0]);
    let translation = block("Translation", false, &language, &[]);
    block("VS_VERSION_INFO", false, &fixed, &[block("StringFileInfo", true, &[], &[table]), block("VarFileInfo", true, &[], &[translation])])
}

/// The .rsrc section: folders by kind, then number, then language, each ending at an entry that points to the data. Returns
/// it with the places the linker must fill in (they hold the data's position within the section).
fn section(all: &[Resource]) -> (Vec<u8>, Vec<u32>) {
    let mut kinds: Vec<u32> = all.iter().map(|r| r.kind).collect();
    kinds.dedup();
    let folder = |entries: usize| 16 + 8 * entries;
    // where each part starts
    let ids_at = folder(kinds.len());
    let languages_at = ids_at + kinds.iter().map(|k| folder(all.iter().filter(|r| r.kind == *k).count())).sum::<usize>();
    let entries_at = languages_at + folder(1) * all.len();
    let mut data_at = entries_at + 16 * all.len();

    let head = |out: &mut Vec<u8>, entries: usize| {
        u32s(out, &[0, 0, 0]);
        u16s(out, &[0, entries as u16]);
    };
    const SUBFOLDER: u32 = 1 << 31;
    let mut out = Vec::new();
    head(&mut out, kinds.len());
    let mut at = ids_at;
    for k in &kinds {
        u32s(&mut out, &[*k, at as u32 | SUBFOLDER]);
        at += folder(all.iter().filter(|r| r.kind == *k).count());
    }
    let mut n = 0;
    for k in &kinds {
        let mine: Vec<_> = all.iter().filter(|r| r.kind == *k).collect();
        head(&mut out, mine.len());
        for r in mine {
            u32s(&mut out, &[r.id, (languages_at + folder(1) * n) as u32 | SUBFOLDER]);
            n += 1;
        }
    }
    for i in 0..all.len() {
        head(&mut out, 1);
        u32s(&mut out, &[ENGLISH_US, (entries_at + 16 * i) as u32]);
    }
    let mut fix = Vec::new();
    for r in all {
        fix.push(out.len() as u32);
        u32s(&mut out, &[data_at as u32, r.data.len() as u32, 0, 0]);
        data_at += r.data.len().div_ceil(4) * 4;
    }
    for r in all {
        out.extend(&r.data);
        align(&mut out);
    }
    (out, fix)
}

/// A COFF object file (x64) with just that section.
fn object(section: &[u8], fix: &[u32]) -> Vec<u8> {
    let data_at = 20 + 40;
    let fixes_at = data_at + section.len();
    let symbols_at = fixes_at + 10 * fix.len();
    let mut o = Vec::new();
    u16s(&mut o, &[0x8664, 1]);
    u32s(&mut o, &[0, symbols_at as u32, 2]);
    u16s(&mut o, &[0, 0]);
    o.extend(b".rsrc\0\0\0");
    u32s(&mut o, &[0, 0, section.len() as u32, data_at as u32, fixes_at as u32, 0]);
    u16s(&mut o, &[fix.len() as u16, 0]);
    u32s(&mut o, &[0x4030_0040]); // readable data, on 4-byte boundaries
    o.extend(section);
    for at in fix {
        u32s(&mut o, &[*at, 0]);
        u16s(&mut o, &[3]); // an address relative to where the program is loaded
    }
    // the section's own symbol, with its details
    o.extend(b".rsrc\0\0\0");
    u32s(&mut o, &[0]);
    u16s(&mut o, &[1, 0]);
    o.extend([3, 1]);
    u32s(&mut o, &[section.len() as u32]);
    u16s(&mut o, &[fix.len() as u16, 0]);
    o.extend([0; 10]);
    u32s(&mut o, &[4]); // an empty table of long names
    o
}

fn main() {
    println!("cargo:rerun-if-changed=build.rs");
    println!("cargo:rerun-if-changed=icon.ico");
    if env::var("CARGO_CFG_TARGET_ARCH").as_deref() != Ok("x86_64") {
        println!("cargo:warning=no icon or manifest: this build script only knows 64-bit PCs");
        return;
    }
    let mut all = icon(&fs::read("icon.ico").expect("icon.ico"));
    all.push(Resource { kind: RT_VERSION, id: 1, data: version() });
    all.push(Resource { kind: RT_MANIFEST, id: 1, data: MANIFEST.as_bytes().to_vec() });
    let (section, fix) = section(&all);
    let to = Path::new(&env::var("OUT_DIR").unwrap()).join("resources.o");
    fs::write(&to, object(&section, &fix)).unwrap();
    println!("cargo:rustc-link-arg-bins={}", to.display());
}
