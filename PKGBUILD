# Maintainer: Jeff C <pub at jeffc dot ca>
# makepkg reads the metadata variables and supplies srcdir and pkgdir.
# shellcheck shell=bash disable=SC2034,SC2154

pkgname=python-rope-mcp-server
pkgver=0.1.2.r23.g2f781d5
pkgrel=1
pkgdesc='MCP server for Python refactoring with Rope'
arch=('any')
url='https://github.com/JeffCarpenter/rope-mcp-server'
license=('MIT')
depends=('python>=3.12' 'python-fastmcp>=2.14.3' 'python-rope>=1.14.0')
makedepends=('git' 'python-build' 'python-hatchling' 'python-hatch-vcs' 'python-installer')
checkdepends=('python-pytest>=1:9.0.2' 'python-pytest-asyncio>=1.3.0')
options=('!debug')

# The Python sources come from the local working tree, including uncommitted changes.
source=('LICENSE')
sha256sums=('1b9f0e39259840d88c8f2846a89d1ee1ac6707e1bf475415ee2857cf9489b7d2')

_checkout=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P) || return

# Keep makepkg's scratch src/ separate from the checkout's Python source.
if [[ ${BUILDDIR:-$_checkout} -ef $_checkout ]]; then
  BUILDDIR="$_checkout/.makepkg"
fi

prepare() {
  # Record the Python version before makepkg rewrites the tracked PKGBUILD.
  rm -rf -- "$srcdir/sdist" "$srcdir/project"
  python -m build --sdist --no-isolation --outdir "$srcdir/sdist" "$_checkout"
  mkdir -p -- "$srcdir/project"
  bsdtar -xf "$srcdir"/sdist/*.tar.gz -C "$srcdir/project" --strip-components 1
}

# Name the package after the checked-out commit, e.g. 0.1.2.r5.gabc1234,
# so a build from past the v0.1.2 tag is not mistaken for 0.1.2.
pkgver() {
  local version
  version=$(git -C "$_checkout" describe --long --tags --abbrev=7) || return
  sed 's/^v//;s/\([^-]*-g\)/r\1/;s/-/./g' <<< "$version"
}

build() {
  rm -rf -- "$srcdir/dist"
  python -m build --wheel --no-isolation --outdir "$srcdir/dist" "$srcdir/project"
}

check() {
  # Test the built wheel, not the source tree, so packaging mistakes fail here.
  local site_packages
  site_packages=$(python -c "import site; print(site.getsitepackages()[0])") || return
  rm -rf -- "$srcdir/test-env"
  python -m installer --destdir="$srcdir/test-env" "$srcdir"/dist/*.whl
  cd -- "$srcdir/project" || return
  PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH="$srcdir/test-env$site_packages" \
    python -m pytest -p pytest_asyncio.plugin
}

package() {
  local site_packages
  site_packages=$(python -c "import site; print(site.getsitepackages()[0])") || return
  python -m installer --destdir="$pkgdir" "$srcdir"/dist/*.whl

  # Reject metadata-only wheels even when check() is skipped.
  if [[ ! -f "$pkgdir$site_packages/rope_mcp_server/server.py" ]]; then
    printf '%s\n' 'error: wheel did not install rope_mcp_server/server.py' >&2
    return 1
  fi

  install -Dm644 "$srcdir/LICENSE" "$pkgdir/usr/share/licenses/$pkgname/LICENSE"
  install -Dm644 "$srcdir/project/README.md" "$pkgdir/usr/share/doc/$pkgname/README.md"
}
