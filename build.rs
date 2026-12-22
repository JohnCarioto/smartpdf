//! Build script for the `smartpdf` native extension.
//!
//! The `pyo3/extension-module` feature intentionally does not link against
//! `libpython`. maturin supplies the right linker flags when it builds the
//! wheel, but a plain `cargo build` / `cargo test` also links the `cdylib`
//! target, which fails on macOS with undefined `_Py*` symbols unless the
//! linker is told to resolve them at load time. This adds
//! `-undefined dynamic_lookup` for the cdylib on macOS (and is a no-op on
//! Linux and Windows).

fn main() {
    pyo3_build_config::add_extension_module_link_args();
}
