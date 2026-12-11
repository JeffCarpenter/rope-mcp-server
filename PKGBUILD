# Maintainer: Jeff C <pub at jeffc dot ca>

pkgname=python-rope-mcp-server
pkgver=0.1.2.r19.g5590373
pkgrel=1
pkgdesc='MCP server for Python refactoring with Rope'
arch=('any')
url='https://github.com/JeffCarpenter/rope-mcp-server'
license=('MIT')
depends=('python>=3.12' 'python-fastmcp>=2.14.3' 'python-rope>=1.14.0')
makedepends=('git' 'python-build' 'python-uv' 'python-hatchling' 'python-hatch-vcs' 'python-installer')
checkdepends=('python-pytest>=1:9.0.2' 'python-pytest-asyncio>=1.3.0')
options=('!debug')

# The Python sources come from the local working tree, including uncommitted changes.
source=('LICENSE')
sha256sums=('1b9f0e39259840d88c8f2846a89d1ee1ac6707e1bf475415ee2857cf9489b7d2')

# makepkg -C and -c can delete their scratch src/ directory. Keep it
# separate from this checkout's Python source when no build dir is set.
if [[ -n ${startdir:-} && ${BUILDDIR:-$startdir} -ef $startdir ]]; then
  BUILDDIR="$startdir/.makepkg"
fi

# Name the package after the checked-out commit, e.g. 0.1.2.r5.gabc1234,
# so a build from past the v0.1.2 tag is not mistaken for 0.1.2.
pkgver() {
  cd "$startdir"
  git describe --long --tags --abbrev=7 | sed 's/^v//;s/\([^-]*-g\)/r\1/;s/-/./g'
}

build() {
  cd "$startdir"
  rm -rf "$srcdir/dist"
  python -m build --wheel --no-isolation --outdir "$srcdir/dist"
}

check() {
  # Test the built wheel, not the source tree, so packaging mistakes fail here.
  local site_packages=$(python -c "import site; print(site.getsitepackages()[0])")
  rm -rf "$srcdir/test-env"
  python -m installer --destdir="$srcdir/test-env" "$srcdir"/dist/*.whl
  cd "$startdir"
  PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH="$srcdir/test-env$site_packages" \
    python -m pytest -p pytest_asyncio.plugin
}

package() {
  python -m installer --destdir="$pkgdir" "$srcdir"/dist/*.whl
  install -Dm644 "$srcdir/LICENSE" "$pkgdir/usr/share/licenses/$pkgname/LICENSE"
  install -Dm644 "$startdir/README.md" "$pkgdir/usr/share/doc/$pkgname/README.md"
}
