"""Maintainers only. No compiler or generation step is needed by plugin authors."""
from pathlib import Path
import subprocess
import tempfile

here = Path(__file__).resolve().parent
with tempfile.TemporaryDirectory(prefix="pcs-prost-") as d:
    root = Path(d)
    (root / "src").mkdir()
    (root / "Cargo.toml").write_text("""[package]
name="pcs-prost-codegen"
version="0.0.0"
edition="2021"
[dependencies]
prost-build="=0.14.1"
prost-types="=0.14.1"
prost="=0.14.1"
prost-derive="=0.14.1"
protoc-bin-vendored="=3.2.0"
""", encoding="utf-8")
    (root / "src/main.rs").write_text("""
fn main() -> std::io::Result<()> {
    let root = std::path::PathBuf::from(std::env::args_os().nth(1).expect("protocol directory"));
    prost_build::Config::new()
        .protoc_executable(protoc_bin_vendored::protoc_bin_path().expect("protoc"))
        .out_dir(root.join("src"))
        .bytes(["."])
        .compile_protos(&[root.join("pcs.proto")], &[root])
}
""", encoding="utf-8")
    subprocess.run(["cargo", "run", "--quiet", "--", str(here)], cwd=root, check=True)
