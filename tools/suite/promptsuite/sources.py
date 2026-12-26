"""Resolve PromptSuite install sources (bundle, repo, HTTPS archive, GitHub release)."""

from __future__ import annotations

import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import re
import shutil
import socket
import ssl
import sys
import tarfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Any

from . import paths, registry
from .launcher import module_argv

DEFAULT_REPO = "lunacloud-ai-dev/prompt-suite"
_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_VERSION_ARG_RE = re.compile(r"^v?[0-9A-Za-z][0-9A-Za-z._+-]{0,63}$")
_SAFE_SEG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,127}$")
_NUMERIC_HOST_RE = re.compile(
    r"^(?:0[xX][0-9a-fA-F]+|0[0-7]*|[0-9]+)(?:\.(?:0[xX][0-9a-fA-F]+|0[0-7]*|[0-9]+)){0,3}$"
)
MAX_DOWNLOAD_BYTES = 100 * 1024 * 1024
MAX_ARCHIVE_MEMBERS = 2000
MAX_EXTRACT_BYTES = 200 * 1024 * 1024


class SourceError(RuntimeError):
    """Raised when an install source cannot be resolved, verified, or extracted safely."""


@dataclass(frozen=True)
class ResolvedSource:
    """Resolved local directory holding Python tool targets."""

    kind: str  # "bundle" | "repo"
    root: Path
    version: str | None
    wheels: dict[str, Path]


def _validate_rel_parts(member_name: str) -> list[str]:
    if not member_name or "\x00" in member_name or member_name.startswith(("/", "\\")):
        raise SourceError(f"unsafe archive entry path: {member_name!r}")
    win = PureWindowsPath(member_name)
    if win.drive or win.is_absolute():
        raise SourceError(f"unsafe archive entry path: {member_name!r}")
    parts = [p for p in member_name.replace("\\", "/").split("/") if p]
    if any(part == ".." for part in parts):
        raise SourceError(f"unsafe path traversal in archive entry: {member_name!r}")
    return parts


def _unwrap_extracted(dest: Path) -> Path:
    entries = list(dest.iterdir())
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    return dest


def _unpack_dir(archive: Path) -> Path:
    base = (paths.cache_dir() / "unpacked").resolve()
    safe_stem = re.sub(r"[^A-Za-z0-9._-]", "_", archive.stem).strip("._-") or "archive"
    digest = hashlib.sha256(str(archive).encode("utf-8")).hexdigest()[:12]
    dest = (base / f"{safe_stem}-{digest}").resolve()
    if not dest.is_relative_to(base) or dest == base:
        raise SourceError(f"unsafe archive unpack path for {archive.name!r}")
    return dest


def _extract_zip(archive: Path, dest: Path) -> Path:
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest.resolve()
    try:
        with zipfile.ZipFile(archive) as zf:
            infos = zf.infolist()
            if len(infos) > MAX_ARCHIVE_MEMBERS:
                raise SourceError(f"zip archive exceeds maximum member count ({MAX_ARCHIVE_MEMBERS})")
            total_bytes = 0
            for info in infos:
                parts = _validate_rel_parts(info.filename)
                if (info.external_attr >> 16) & 0o170000 == 0o120000:
                    raise SourceError(f"unsafe symlink in zip archive: {info.filename!r}")
                target = dest_resolved.joinpath(*parts)
                if not target.resolve().is_relative_to(dest_resolved):
                    raise SourceError(f"unsafe zip extraction path: {info.filename!r}")
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, target.open("wb") as dst:
                    while True:
                        chunk = src.read(65536)
                        if not chunk:
                            break
                        total_bytes += len(chunk)
                        if total_bytes > MAX_EXTRACT_BYTES:
                            raise SourceError(
                                f"zip archive exceeds maximum extracted size ({MAX_EXTRACT_BYTES} bytes)"
                            )
                        dst.write(chunk)
    except (zipfile.BadZipFile, OSError, EOFError, zlib.error) as exc:
        raise SourceError(f"failed to extract zip archive {archive}: {exc}") from exc
    return _unwrap_extracted(dest)


def _extract_tar(archive: Path, dest: Path) -> Path:
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest.resolve()
    try:
        with tarfile.open(archive, "r:*") as tf:
            member_count = 0
            total_bytes = 0
            while (member := tf.next()) is not None:
                member_count += 1
                if member_count > MAX_ARCHIVE_MEMBERS:
                    raise SourceError(f"tar archive exceeds maximum member count ({MAX_ARCHIVE_MEMBERS})")
                parts = _validate_rel_parts(member.name)
                if (
                    member.type == tarfile.GNUTYPE_SPARSE
                    or any(k.startswith("GNU.sparse") for k in member.pax_headers)
                    or member.issym()
                    or member.islnk()
                    or not (member.isfile() or member.isdir())
                ):
                    raise SourceError(f"unsafe archive member {member.name!r}")
                if member.size < 0:
                    raise SourceError(f"invalid archive member size for {member.name!r}")
                target = dest_resolved.joinpath(*parts)
                if not target.resolve().is_relative_to(dest_resolved):
                    raise SourceError(f"unsafe tar extraction path: {member.name!r}")
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                src = tf.extractfile(member)
                if src is None:
                    raise SourceError(f"failed to read archive member {member.name!r}")
                with src, target.open("wb") as dst:
                    while chunk := src.read(65536):
                        total_bytes += len(chunk)
                        if total_bytes > MAX_EXTRACT_BYTES:
                            raise SourceError(
                                f"tar archive exceeds maximum extracted size ({MAX_EXTRACT_BYTES} bytes)"
                            )
                        dst.write(chunk)
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise SourceError(f"failed to extract tar archive {archive}: {exc}") from exc
    return _unwrap_extracted(dest)


def extract_archive(archive: Path, dest: Path) -> Path:
    """Safely extract a `.zip` or `.tar.gz`/`.tgz` bundle archive into `dest`."""
    lower = archive.name.lower()
    if lower.endswith(".zip"):
        return _extract_zip(archive, dest)
    if lower.endswith(".tar.gz") or lower.endswith(".tgz"):
        return _extract_tar(archive, dest)
    raise SourceError(f"unsupported archive format: {archive.name} (expected .zip or .tar.gz)")


def _is_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return _is_public_ip(ip.ipv4_mapped)
    return ip.is_global and not (
        ip.is_multicast
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_unspecified
    )


def _resolve_host_ips(host: str, port: int) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise SourceError(f"failed to resolve host {host!r}: {exc}") from exc
    ips: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for info in infos:
        addr = info[4][0]
        if isinstance(addr, str):
            raw_ip = addr.split("%", 1)[0]
            try:
                ips.append(ipaddress.ip_address(raw_ip))
            except ValueError as exc:
                raise SourceError(f"invalid resolved address {addr!r} for {host!r}") from exc
    if not ips:
        raise SourceError(f"host {host!r} resolved to no IP addresses")
    return ips


def _validate_https_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise SourceError(f"refusing non-HTTPS URL: {url}")
    if parsed.username is not None or parsed.password is not None:
        raise SourceError(f"refusing URL with embedded credentials: {url}")
    host = parsed.hostname.lower().rstrip(".")
    if host == "localhost" or host.endswith(".localhost"):
        raise SourceError(f"refusing localhost URL: {url}")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        if not _is_public_ip(ip):
            raise SourceError(f"refusing private or non-routable IP URL: {url}")
        return url
    if _NUMERIC_HOST_RE.fullmatch(host):
        raise SourceError(f"refusing non-canonical numeric host URL: {url}")
    for addr in _resolve_host_ips(host, parsed.port or 443):
        if not _is_public_ip(addr):
            raise SourceError(f"refusing hostname resolving to non-public IP: {url}")
    return url


def _validate_github_asset_url(url: str) -> str:
    _validate_https_url(url)
    host = (urllib.parse.urlparse(url).hostname or "").lower().rstrip(".")
    if host != "github.com" and not host.endswith(".githubusercontent.com"):
        raise SourceError(f"refusing non-GitHub release asset URL: {url}")
    return url


class _HttpsRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        _validate_https_url(resolved)
        return super().redirect_request(req, fp, code, msg, headers, resolved)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS connection that dials only IPs it has validated as public.

    The hostname is resolved once here, every answer is checked, and the socket
    is opened to a checked IP. TLS still verifies the certificate for the
    original hostname, so a DNS rebind between validation and connect cannot
    move the request to a private address.
    """

    source_address: tuple[str, int] | None
    _context: ssl.SSLContext

    def connect(self) -> None:
        host = self.host.strip("[]").lower().rstrip(".")
        if host == "localhost" or host.endswith(".localhost"):
            raise SourceError(f"refusing localhost host: {self.host}")
        try:
            literal: ipaddress.IPv4Address | ipaddress.IPv6Address | None = ipaddress.ip_address(host)
        except ValueError:
            literal = None
        if literal is not None:
            if not _is_public_ip(literal):
                raise SourceError(f"refusing private or non-routable IP host: {self.host}")
            target_ips = [literal]
        else:
            if _NUMERIC_HOST_RE.fullmatch(host):
                raise SourceError(f"refusing non-canonical numeric host: {self.host}")
            target_ips = _resolve_host_ips(host, self.port or 443)
            if not all(_is_public_ip(ip) for ip in target_ips):
                raise SourceError(f"refusing hostname resolving to non-public IP: {self.host}")
        last_error: OSError | None = None
        sock: socket.socket | None = None
        for ip in target_ips:
            try:
                sock = socket.create_connection((str(ip), self.port), self.timeout, self.source_address)
                break
            except OSError as exc:
                last_error = exc
        if sock is None:
            raise last_error or SourceError(f"could not connect to {self.host}")
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    _context: ssl.SSLContext

    def __init__(self) -> None:
        super().__init__(context=ssl.create_default_context())

    def https_open(self, req: urllib.request.Request) -> Any:
        return self.do_open(_PinnedHTTPSConnection, req, context=self._context)


def _proxy_configured() -> bool:
    return bool(urllib.request.getproxies().get("https"))


def _open_url(req: urllib.request.Request, *, timeout: int = 30) -> Any:
    # With an HTTPS proxy the proxy resolves the target itself, so the IP pin
    # cannot apply. Fall back to the standard opener in that case.
    if _proxy_configured():
        return urllib.request.build_opener(_HttpsRedirectHandler).open(req, timeout=timeout)
    return urllib.request.build_opener(_PinnedHTTPSHandler, _HttpsRedirectHandler).open(req, timeout=timeout)


def _fetch_bytes(url: str, *, max_bytes: int = MAX_DOWNLOAD_BYTES) -> bytes:
    _validate_https_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": "promptsuite"})
    try:
        with _open_url(req, timeout=30) as resp:
            buf = bytearray()
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                buf.extend(chunk)
                if len(buf) > max_bytes:
                    raise SourceError(f"download exceeded maximum size ({max_bytes} bytes): {url}")
            return bytes(buf)
    except (urllib.error.URLError, OSError) as exc:
        raise SourceError(f"download failed for {url}: {exc}") from exc


def _fetch_json(url: str) -> dict[str, Any]:
    raw = _fetch_bytes(url)
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise SourceError(f"invalid JSON from {url}: {exc}") from exc
    if not isinstance(parsed, dict):
        raise SourceError(f"unexpected JSON payload from {url}")
    return parsed


def verify_sha256_digest(archive: Path, expected_sha256: str) -> None:
    """Verify `archive` against an expected 64-char hex SHA-256 digest."""
    expected = expected_sha256.strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise SourceError(f"invalid SHA-256 digest: {expected_sha256!r}")
    digest = hashlib.sha256()
    with archive.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    actual = digest.hexdigest().lower()
    if not hmac.compare_digest(actual, expected):
        raise SourceError(
            f"SHA-256 mismatch for {archive.name}: expected {expected}, got {actual}"
        )


def verify_sha256sums(archive: Path, sums_text: str) -> None:
    """Verify `archive` against an expected entry inside `SHA256SUMS`."""
    expected: str | None = None
    for line in sums_text.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2:
            continue
        digest, name = parts[0].lower(), parts[1].lstrip("*").strip()
        if Path(name).name == archive.name and re.fullmatch(r"[0-9a-f]{64}", digest):
            expected = digest
            break
    if expected is None:
        raise SourceError(f"no SHA-256 entry for {archive.name} in SHA256SUMS")
    verify_sha256_digest(archive, expected)


def _download_github_release(
    *, version: str | None, repo: str | None
) -> Path:
    slug = repo or os.environ.get("PROMPTSUITE_REPO") or DEFAULT_REPO
    if ".." in slug or not _REPO_SLUG_RE.fullmatch(slug):
        raise SourceError(f"invalid GitHub repository slug: {slug!r}")
    if repo is None and os.environ.get("PROMPTSUITE_REPO") and slug != DEFAULT_REPO:
        sys.stderr.write(f"warning: downloading releases from non-default repository {slug} (PROMPTSUITE_REPO)\n")
    if version:
        if ".." in version or not _VERSION_ARG_RE.fullmatch(version):
            raise SourceError(f"invalid release version: {version!r}")
        clean = version.lstrip("v")
        api_url = f"https://api.github.com/repos/{slug}/releases/tags/v{clean}"
    else:
        api_url = f"https://api.github.com/repos/{slug}/releases/latest"
    release = _fetch_json(api_url)
    tag = str(release.get("tag_name") or (f"v{version.lstrip('v')}" if version else "latest"))
    if ".." in tag or not _SAFE_SEG_RE.fullmatch(tag):
        raise SourceError(f"unsafe release tag_name: {tag!r}")
    assets = release.get("assets")
    if not isinstance(assets, list):
        raise SourceError(f"release {tag} has no assets list")
    archive_asset: dict[str, Any] | None = None
    sums_asset: dict[str, Any] | None = None
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "")
        if name.startswith("promptsuite-") and name.endswith(".tar.gz"):
            archive_asset = asset
        elif name == "SHA256SUMS":
            sums_asset = asset
    if not archive_asset or not sums_asset:
        raise SourceError(
            f"release {tag} is missing promptsuite-*.tar.gz or SHA256SUMS"
        )
    asset_name = str(archive_asset["name"])
    if ".." in asset_name or not _SAFE_SEG_RE.fullmatch(asset_name):
        raise SourceError(f"unsafe release asset name: {asset_name!r}")
    archive_url = _validate_github_asset_url(str(archive_asset.get("browser_download_url") or ""))
    sums_url = _validate_github_asset_url(str(sums_asset.get("browser_download_url") or ""))
    stage = paths.cache_dir() / f"github-{tag}"
    stage.mkdir(parents=True, exist_ok=True)
    archive_path = stage / asset_name
    try:
        archive_path.write_bytes(_fetch_bytes(archive_url))
        sums_text = _fetch_bytes(sums_url).decode("utf-8", errors="replace")
        verify_sha256sums(archive_path, sums_text)
        return extract_archive(archive_path, stage / "unpacked")
    except BaseException:
        archive_path.unlink(missing_ok=True)
        raise


def _resolve_bundle(bundle_dir: Path, *, allow_sdist: bool = True) -> ResolvedSource:
    wheels: dict[str, Path] = {}
    for tool in registry.PYTHON_TOOLS:
        stem = registry.TOOL_META[tool]["wheel"]
        matches = sorted(bundle_dir.glob(f"{stem}-*.whl"))
        if not matches and allow_sdist:
            matches = sorted(bundle_dir.glob(f"{stem}-*.tar.gz"))
        if matches:
            wheels[tool] = matches[-1]
    if not wheels and not allow_sdist:
        raise SourceError(f"remote bundle {bundle_dir} contains no PromptSuite wheels (.whl)")
    if not wheels:
        raise SourceError(f"directory {bundle_dir} contains no PromptSuite packages")
    version: str | None = None
    if version is None and wheels:
        first = next(iter(wheels.values())).name
        parts = first.split("-")
        if len(parts) >= 2:
            version = parts[1].removesuffix(".tar.gz")
    return ResolvedSource(
        kind="bundle",
        root=bundle_dir,
        version=version,
        wheels=wheels,
    )


def _resolve_repo(repo_dir: Path) -> ResolvedSource:
    ver_file = repo_dir / "VERSION"
    version = ver_file.read_text(encoding="utf-8").strip() if ver_file.is_file() else None
    wheels = {
        tool: repo_dir / "tools" / tool
        for tool in registry.PYTHON_TOOLS
        if (repo_dir / "tools" / tool).is_dir()
    }
    return ResolvedSource(
        kind="repo",
        root=repo_dir,
        version=version,
        wheels=wheels,
    )


def resolve_source(
    from_arg: str | None = None,
    github_version: str | None = None,
    *,
    use_github: bool = False,
    repo: str | None = None,
    sha256: str | None = None,
    cwd: str | Path | None = None,
) -> ResolvedSource:
    """Resolve install source from `--from`, `--github`, or auto-detected local folder."""
    if from_arg:
        if "://" in from_arg:
            parsed = urllib.parse.urlparse(from_arg)
            raw_name = Path(parsed.path).name
            if not raw_name:
                filename = "bundle.tar.gz"
            elif ".." in raw_name or not _SAFE_SEG_RE.fullmatch(raw_name):
                raise SourceError(f"unsafe archive filename in URL: {raw_name!r}")
            else:
                filename = raw_name
            data = _fetch_bytes(from_arg)
            dl_dir = paths.cache_dir() / "downloads"
            dl_dir.mkdir(parents=True, exist_ok=True)
            archive_path = dl_dir / filename
            archive_path.write_bytes(data)
            try:
                if sha256:
                    verify_sha256_digest(archive_path, sha256)
                else:
                    sys.stderr.write(
                        "warning: SHA256SUMS is fetched from the same host as the archive; "
                        "pass --sha256 for stronger verification\n"
                    )
                    sums_url = urllib.parse.urljoin(from_arg, "SHA256SUMS")
                    try:
                        sums_text = _fetch_bytes(sums_url, max_bytes=1024 * 1024).decode("utf-8", errors="replace")
                    except SourceError as exc:
                        raise SourceError(
                            f"failed to verify remote archive {from_arg}: pass --sha256 or host SHA256SUMS beside the archive ({exc})"
                        ) from exc
                    verify_sha256sums(archive_path, sums_text)
                root = extract_archive(archive_path, _unpack_dir(archive_path))
            except BaseException:
                archive_path.unlink(missing_ok=True)
                raise
            return _resolve_bundle(root, allow_sdist=False)
        local = Path(from_arg).expanduser().resolve()
        if local.is_file():
            root = extract_archive(local, _unpack_dir(local))
            return _resolve_bundle(root)
        if not local.is_dir():
            raise SourceError(f"source path not found: {local}")
        if paths.is_repo_dir(local):
            return _resolve_repo(local)
        return _resolve_bundle(local)

    if use_github or github_version:
        root = _download_github_release(version=github_version, repo=repo)
        return _resolve_bundle(root, allow_sdist=False)

    detected = paths.detect_local_source(cwd)
    if detected is None:
        raise SourceError(
            "could not detect a local PromptSuite bundle or repository checkout; "
            "pass `--from <path-or-url>` or `--github [version]`"
        )
    kind, root = detected
    return _resolve_repo(root) if kind == "repo" else _resolve_bundle(root)


def detect_installer(choice: str = "auto") -> str:
    """Return 'uv' or 'pip' according to `choice` and available executables."""
    if choice == "uv":
        if not shutil.which("uv"):
            raise SourceError("`uv` not found on PATH; use `--installer pip` or install uv")
        return "uv"
    if choice == "pip":
        return "pip"
    return "uv" if shutil.which("uv") else "pip"


def _in_virtualenv() -> bool:
    return sys.prefix != getattr(sys, "base_prefix", sys.prefix)


def build_install_cmd(installer: str, target: Path, *, force: bool = False) -> list[str]:
    """Install into the interpreter running the suite, so hooks can call `<python> -m <tool>`.

    Never `uv tool install`/pipx: those give each tool its own venv and console-script exe,
    which managed clients block and the Copilot sandbox cannot resolve.
    """
    is_wheel = target.suffix.lower() == ".whl"
    if installer == "uv":
        cmd = ["uv", "pip", "install", "--python", sys.executable]
        if is_wheel:
            cmd.extend(["--no-index", "--no-deps"])
        if force:
            cmd.append("--reinstall")
        cmd.append(str(target))
        return cmd
    cmd = module_argv("pip", "install")
    if is_wheel:
        cmd.extend(["--no-index", "--no-deps", "--disable-pip-version-check"])
    if not _in_virtualenv():
        cmd.append("--user")
    if force:
        cmd.append("--force-reinstall")
    cmd.append(str(target))
    return cmd


def build_uninstall_cmd(installer: str, package_name: str) -> list[str]:
    if installer == "uv":
        return ["uv", "pip", "uninstall", "--python", sys.executable, package_name]
    return module_argv("pip", "uninstall", "-y", package_name)
