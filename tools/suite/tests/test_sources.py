"""Tests for promptsuite.sources."""

from __future__ import annotations

import hashlib
import io
import ipaddress
import json
import os
import socket
import stat
import sys
import tarfile
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest import mock

from promptsuite import paths, sources


def _make_bundle(bundle: Path, version: str = "1.8.0") -> None:
    bundle.mkdir(parents=True, exist_ok=True)
    for stem in ("promptsuite_telemetry", "promptsuite_compact", "promptsuite_library"):
        (bundle / f"{stem}-{version}-py3-none-any.whl").write_bytes(b"whl")


def _make_repo(repo: Path, version: str = "1.3.0") -> None:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "VERSION").write_text(f"{version}\n", encoding="utf-8")
    for mod in ("telemetry", "compact", "library"):
        (repo / "tools" / mod).mkdir(parents=True)


class TestSources(unittest.TestCase):
    def test_resolve_repo_and_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = {"PROMPTSUITE_HOME": str(root / "suite")}
            repo = root / "repo"
            _make_repo(repo)
            bundle = root / "bundle"
            _make_bundle(bundle, "1.8.0")

            with mock.patch.dict(os.environ, env, clear=False):
                src_repo = sources.resolve_source(cwd=repo)
                self.assertEqual(src_repo.kind, "repo")
                self.assertEqual(src_repo.version, "1.3.0")
                src_repo_explicit = sources.resolve_source(from_arg=str(repo))
                self.assertEqual(src_repo_explicit.kind, "repo")

                src_bundle = sources.resolve_source(from_arg=str(bundle))
                self.assertEqual(src_bundle.kind, "bundle")
                self.assertEqual(src_bundle.version, "1.8.0")

            empty = root / "empty"
            empty.mkdir()
            with self.assertRaises(sources.SourceError):
                sources.resolve_source(from_arg=str(empty))
            with self.assertRaises(sources.SourceError):
                sources.resolve_source(from_arg=str(root / "missing"))
            with self.assertRaises(sources.SourceError):
                sources.resolve_source(cwd=empty)

            # sdist fallback & version from wheel
            sdist_dir = root / "sdist"
            sdist_dir.mkdir()
            (sdist_dir / "promptsuite_telemetry-2.0.0.tar.gz").write_bytes(b"tar")
            resolved_sdist = sources.resolve_source(from_arg=str(sdist_dir))
            self.assertEqual(resolved_sdist.version, "2.0.0")

    def test_archive_extraction_and_security(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bundle_src = root / "promptsuite-1.8.0"
            _make_bundle(bundle_src, "1.8.0")

            # Valid tar.gz and zip
            tgz = root / "promptsuite-1.8.0.tar.gz"
            with tarfile.open(tgz, "w:gz") as tf:
                tf.add(bundle_src, arcname="promptsuite-1.8.0")
            zfile = root / "promptsuite-1.8.0.zip"
            with zipfile.ZipFile(zfile, "w") as zf:
                for p in bundle_src.rglob("*"):
                    if p.is_file():
                        zf.write(p, arcname=f"promptsuite-1.8.0/{p.relative_to(bundle_src)}")

            with mock.patch.dict(os.environ, {"PROMPTSUITE_HOME": str(root / "suite")}):
                res_tar = sources.resolve_source(from_arg=str(tgz))
                self.assertEqual(res_tar.version, "1.8.0")
                res_zip = sources.resolve_source(from_arg=str(zfile))
                self.assertEqual(res_zip.version, "1.8.0")
                # Regression: `...zip` has stem `..`; must unpack inside `unpacked/`, never wiping cache_dir
                sentinel = paths.cache_dir() / "sentinel.txt"
                sentinel.parent.mkdir(parents=True, exist_ok=True)
                sentinel.write_text("keep", encoding="utf-8")
                dot_zip = root / "...zip"
                dot_zip.write_bytes(zfile.read_bytes())
                res_dots = sources.resolve_source(from_arg=str(dot_zip))
                self.assertEqual(res_dots.version, "1.8.0")
                self.assertTrue(sentinel.is_file())
                with mock.patch.object(Path, "is_relative_to", return_value=False):
                    with self.assertRaises(sources.SourceError):
                        sources._unpack_dir(zfile)
                # Re-extract over existing dest
                sources.extract_archive(tgz, root / "out_tgz")
                sources.extract_archive(tgz, root / "out_tgz")
                sources.extract_archive(zfile, root / "out_zip")
                sources.extract_archive(zfile, root / "out_zip")

            # Flat zip (no top-level wrapper dir)
            flat_zip = root / "flat.zip"
            with zipfile.ZipFile(flat_zip, "w") as zf:
                zf.writestr("a.txt", "hello")
            unwrapped = sources.extract_archive(flat_zip, root / "flat_out")
            self.assertEqual(unwrapped, root / "flat_out")

            # Unsafe zip traversal
            evil_zip = root / "evil.zip"
            with zipfile.ZipFile(evil_zip, "w") as zf:
                zf.writestr("../escape.txt", "boom")
            with self.assertRaises(sources.SourceError):
                sources.extract_archive(evil_zip, root / "x1")

            # Unsafe zip absolute / drive / symlink
            abs_zip = root / "abs.zip"
            with zipfile.ZipFile(abs_zip, "w") as zf:
                zf.writestr("/etc/passwd", "boom")
            with self.assertRaises(sources.SourceError):
                sources.extract_archive(abs_zip, root / "x2")

            drv_zip = root / "drv.zip"
            with zipfile.ZipFile(drv_zip, "w") as zf:
                zf.writestr("C:evil.txt", "boom")
            with self.assertRaises(sources.SourceError):
                sources.extract_archive(drv_zip, root / "x3")

            sym_zip = root / "sym.zip"
            with zipfile.ZipFile(sym_zip, "w") as zf:
                zi = zipfile.ZipInfo("link")
                zi.external_attr = (stat.S_IFLNK | 0o777) << 16
                zf.writestr(zi, "/etc/passwd")
            with self.assertRaises(sources.SourceError):
                sources.extract_archive(sym_zip, root / "x4")

            # Unsafe tar symlink
            sym_tar = root / "sym.tar.gz"
            with tarfile.open(sym_tar, "w:gz") as tf:
                ti = tarfile.TarInfo("link")
                ti.type = tarfile.SYMTYPE
                ti.linkname = "/etc/passwd"
                tf.addfile(ti)
            with self.assertRaises(sources.SourceError):
                sources.extract_archive(sym_tar, root / "x5")

            # Unsupported extension
            bad_ext = root / "bad.bin"
            bad_ext.write_bytes(b"123")
            with self.assertRaises(sources.SourceError):
                sources.extract_archive(bad_ext, root / "x6")

    def test_github_and_https_download_with_sha256_verification(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bundle_src = root / "promptsuite-1.8.0"
            _make_bundle(bundle_src, "1.8.0")
            tgz = root / "promptsuite-1.8.0.tar.gz"
            with tarfile.open(tgz, "w:gz") as tf:
                tf.add(bundle_src, arcname="promptsuite-1.8.0")
            tgz_bytes = tgz.read_bytes()
            digest = hashlib.sha256(tgz_bytes).hexdigest()
            sums = f"{digest}  promptsuite-1.8.0.tar.gz\n".encode("utf-8")
            release_meta = json.dumps({
                "tag_name": "v1.8.0",
                "assets": [
                    {"name": "ignore.txt", "browser_download_url": "https://github.com/lunacloud-ai-dev/prompt-suite/releases/download/v1.8.0/ignore.txt"},
                    "bad",
                    {"name": "promptsuite-1.8.0.tar.gz", "browser_download_url": "https://github.com/lunacloud-ai-dev/prompt-suite/releases/download/v1.8.0/promptsuite-1.8.0.tar.gz"},
                    {"name": "SHA256SUMS", "browser_download_url": "https://objects.githubusercontent.com/github-production-release-asset/SHA256SUMS"},
                ],
            }).encode("utf-8")

            def fake_open_url(req, timeout=30):
                url = req.full_url
                if "releases/" in url and "download/" not in url:
                    return io.BytesIO(release_meta)
                if url.endswith("promptsuite-1.8.0.tar.gz"):
                    return io.BytesIO(tgz_bytes)
                if url.endswith("SHA256SUMS"):
                    return io.BytesIO(sums)
                raise AssertionError(f"unexpected URL {url}")

            pub_dns = [ipaddress.ip_address("93.184.216.34")]
            env = {"PROMPTSUITE_HOME": str(root / "suite")}
            with (
                mock.patch.dict(os.environ, env, clear=False),
                mock.patch("promptsuite.sources._resolve_host_ips", return_value=pub_dns),
                mock.patch("promptsuite.sources._open_url", side_effect=fake_open_url),
            ):
                src = sources.resolve_source(github_version="1.8.0", use_github=True)
                self.assertEqual(src.version, "1.8.0")
                src_latest = sources.resolve_source(use_github=True)
                self.assertEqual(src_latest.version, "1.8.0")
                # Remote archive with sibling SHA256SUMS
                src_https = sources.resolve_source(from_arg="https://example.com/dl/promptsuite-1.8.0.tar.gz")
                self.assertEqual(src_https.version, "1.8.0")
                # Remote archive with explicit sha256 digest
                src_pin = sources.resolve_source(from_arg="https://example.com/dl/promptsuite-1.8.0.tar.gz", sha256=digest)
                self.assertEqual(src_pin.version, "1.8.0")
                # Explicit sha256 mismatch or invalid format cleans up downloaded archive
                with self.assertRaises(sources.SourceError):
                    sources.resolve_source(from_arg="https://example.com/dl/promptsuite-1.8.0.tar.gz", sha256="badhex")
                with self.assertRaises(sources.SourceError):
                    sources.resolve_source(from_arg="https://example.com/dl/promptsuite-1.8.0.tar.gz", sha256="0" * 64)

            # Non-HTTPS URL rejected
            with self.assertRaises(sources.SourceError):
                sources.resolve_source(from_arg="http://example.com/bundle.tar.gz")

            # SHA-256 mismatch and missing entry
            with self.assertRaises(sources.SourceError):
                sources.verify_sha256sums(tgz, "badline\n" + "0" * 64 + "  promptsuite-1.8.0.tar.gz\n")
            with self.assertRaises(sources.SourceError):
                sources.verify_sha256sums(tgz, f"{digest}  other.tar.gz\n")

            # Non-GitHub asset URL host rejected
            evil_asset = json.dumps({
                "tag_name": "v1.0.0",
                "assets": [
                    {"name": "promptsuite-1.0.0.tar.gz", "browser_download_url": "https://evil.example/a.tar.gz"},
                    {"name": "SHA256SUMS", "browser_download_url": "https://github.com/lunacloud-ai-dev/prompt-suite/releases/download/v1.0.0/SHA256SUMS"},
                ],
            }).encode("utf-8")
            with (
                mock.patch("promptsuite.sources._resolve_host_ips", return_value=pub_dns),
                mock.patch("promptsuite.sources._open_url", return_value=io.BytesIO(evil_asset)),
            ):
                with self.assertRaises(sources.SourceError):
                    sources.resolve_source(use_github=True)

            # Network/JSON error branches
            with mock.patch("promptsuite.sources._resolve_host_ips", return_value=pub_dns):
                with mock.patch("promptsuite.sources._open_url", side_effect=urllib.error.URLError("offline")):
                    with self.assertRaises(sources.SourceError):
                        sources.resolve_source(use_github=True)
                with mock.patch("promptsuite.sources._open_url", return_value=io.BytesIO(b"not json")):
                    with self.assertRaises(sources.SourceError):
                        sources.resolve_source(use_github=True)
                with mock.patch("promptsuite.sources._open_url", return_value=io.BytesIO(b"[]")):
                    with self.assertRaises(sources.SourceError):
                        sources.resolve_source(use_github=True)
                with mock.patch("promptsuite.sources._open_url", return_value=io.BytesIO(b'{"tag_name": "v1"}')):
                    with self.assertRaises(sources.SourceError):
                        sources.resolve_source(use_github=True)
                with mock.patch("promptsuite.sources._open_url", return_value=io.BytesIO(b'{"tag_name": "v1", "assets": []}')):
                    with self.assertRaises(sources.SourceError):
                        sources.resolve_source(use_github=True)

    def test_ssrf_redirects_caps_corrupt_archives_and_cleanup(self) -> None:
        import urllib.request

        # Blocked hosts/schemes/IPs/credentials/numeric aliases
        for bad_url in (
            "http://example.com/bundle.tar.gz",
            "https://user:pass@example.com/bundle.tar.gz",
            "https://localhost/bundle.tar.gz",
            "https://foo.localhost/bundle.tar.gz",
            "https://127.0.0.1/bundle.tar.gz",
            "https://10.0.0.1/bundle.tar.gz",
            "https://169.254.169.254/latest",
            "https://224.0.0.1/bundle.tar.gz",
            "https://[::1]/bundle.tar.gz",
            "https://[::ffff:127.0.0.1]/bundle.tar.gz",
            "https://2130706433/bundle.tar.gz",
            "https://0x7f000001/bundle.tar.gz",
            "https://127.1/bundle.tar.gz",
            "https://",
        ):
            with self.subTest(bad_url=bad_url), self.assertRaises(sources.SourceError):
                sources._validate_https_url(bad_url)

        # Public literal IP and DNS resolution validation via socket.getaddrinfo
        with mock.patch("socket.getaddrinfo", return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]):
            self.assertEqual(sources._validate_https_url("https://93.184.216.34/b.tar.gz"), "https://93.184.216.34/b.tar.gz")
            self.assertEqual(sources._validate_https_url("https://[::ffff:93.184.216.34]/b.tar.gz"), "https://[::ffff:93.184.216.34]/b.tar.gz")
            self.assertEqual(sources._validate_https_url("https://example.com/b.tar.gz"), "https://example.com/b.tar.gz")
        with mock.patch("socket.getaddrinfo", return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]):
            with self.assertRaises(sources.SourceError):
                sources._validate_https_url("https://localtest.me/b.tar.gz")
        with mock.patch("socket.getaddrinfo", side_effect=OSError("dns failed")):
            with self.assertRaises(sources.SourceError):
                sources._validate_https_url("https://nxdomain.invalid/b.tar.gz")
        with mock.patch("socket.getaddrinfo", return_value=[]):
            with self.assertRaises(sources.SourceError):
                sources._resolve_host_ips("empty.example", 443)
        with mock.patch("socket.getaddrinfo", return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("not-an-ip", 443))]):
            with self.assertRaises(sources.SourceError):
                sources._resolve_host_ips("badip.example", 443)

        # Redirect handler blocks downgrade / loopback and allows HTTPS->HTTPS
        pub_dns = [ipaddress.ip_address("93.184.216.34")]
        with mock.patch("promptsuite.sources._resolve_host_ips", return_value=pub_dns):
            handler = sources._HttpsRedirectHandler()
            orig_req = urllib.request.Request("https://example.com/start")
            for redir in ("http://example.com/next", "https://127.0.0.1/next", "//192.168.1.1/next"):
                with self.assertRaises(sources.SourceError):
                    handler.redirect_request(orig_req, io.BytesIO(), 302, "Found", {}, redir)
            ok_req = handler.redirect_request(orig_req, io.BytesIO(), 302, "Found", {}, "/v2/bundle.tar.gz")
            self.assertIsNotNone(ok_req)
            assert ok_req is not None
            self.assertEqual(ok_req.full_url, "https://example.com/v2/bundle.tar.gz")

            # _open_url builds opener cleanly
            fake_opener = mock.MagicMock()
            fake_opener.open.return_value = io.BytesIO(b"ok")
            with mock.patch("urllib.request.build_opener", return_value=fake_opener):
                self.assertEqual(sources._open_url(orig_req).read(), b"ok")

            # Download size cap
            with mock.patch("promptsuite.sources._open_url", return_value=io.BytesIO(b"x" * 20)):
                with self.assertRaises(sources.SourceError):
                    sources._fetch_bytes("https://example.com/big.tar.gz", max_bytes=10)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = {"PROMPTSUITE_HOME": str(root / "suite")}
            with mock.patch.dict(os.environ, env, clear=False), mock.patch("promptsuite.sources._resolve_host_ips", return_value=pub_dns):
                # Invalid repo slug / version / URL filename
                with self.assertRaises(sources.SourceError):
                    sources._download_github_release(version=None, repo="../evil")
                with self.assertRaises(sources.SourceError):
                    sources._download_github_release(version="../../evil", repo=None)
                with self.assertRaises(sources.SourceError):
                    sources.resolve_source(from_arg="https://example.com/bad%20name.tar.gz")

                # Empty basename falls back to bundle.tar.gz and missing SHA256SUMS removes cached download
                with mock.patch("promptsuite.sources._open_url", side_effect=[io.BytesIO(b"corrupt"), urllib.error.URLError("404")]):
                    with self.assertRaises(sources.SourceError):
                        sources.resolve_source(from_arg="https://example.com/")
                self.assertFalse((paths.cache_dir() / "downloads" / "bundle.tar.gz").exists())

                # Unsafe tag / asset name / failed sha256 cleanup
                bad_tag = json.dumps({"tag_name": "../../evil", "assets": []}).encode("utf-8")
                with mock.patch("promptsuite.sources._open_url", return_value=io.BytesIO(bad_tag)):
                    with self.assertRaises(sources.SourceError):
                        sources._download_github_release(version="1.0.0", repo=None)

                bad_asset = json.dumps({
                    "tag_name": "v1.0.0",
                    "assets": [
                        {"name": "promptsuite-../evil.tar.gz", "browser_download_url": "https://github.com/a/b/releases/a"},
                        {"name": "SHA256SUMS", "browser_download_url": "https://github.com/a/b/releases/s"},
                    ],
                }).encode("utf-8")
                with mock.patch("promptsuite.sources._open_url", return_value=io.BytesIO(bad_asset)):
                    with self.assertRaises(sources.SourceError):
                        sources._download_github_release(version="1.0.0", repo=None)

                mismatch_meta = json.dumps({
                    "tag_name": "v1.0.0",
                    "assets": [
                        {"name": "promptsuite-1.0.0.tar.gz", "browser_download_url": "https://github.com/a/b/releases/a.tar.gz"},
                        {"name": "SHA256SUMS", "browser_download_url": "https://github.com/a/b/releases/SHA256SUMS"},
                    ],
                }).encode("utf-8")

                def fake_mismatch(req, timeout=30):
                    if "api.github.com" in req.full_url:
                        return io.BytesIO(mismatch_meta)
                    if req.full_url.endswith("a.tar.gz"):
                        return io.BytesIO(b"tampered")
                    return io.BytesIO(("0" * 64 + "  promptsuite-1.0.0.tar.gz\n").encode("utf-8"))

                with mock.patch("promptsuite.sources._open_url", side_effect=fake_mismatch):
                    with self.assertRaises(sources.SourceError):
                        sources._download_github_release(version="1.0.0", repo=None)
                self.assertFalse((paths.cache_dir() / "github-v1.0.0" / "promptsuite-1.0.0.tar.gz").exists())

            # Null byte, corrupt archives, member count & extract byte caps
            with self.assertRaises(sources.SourceError):
                sources._validate_rel_parts("a\x00b")

            corrupt_zip = root / "corrupt.zip"
            corrupt_zip.write_bytes(b"not a zip")
            with self.assertRaises(sources.SourceError):
                sources.extract_archive(corrupt_zip, root / "cz")

            corrupt_tar = root / "corrupt.tar.gz"
            corrupt_tar.write_bytes(b"not a tar")
            with self.assertRaises(sources.SourceError):
                sources.extract_archive(corrupt_tar, root / "ct")

            # Zip with directory entry + 3 files for count/size cap and containment tests
            cap_zip = root / "cap.zip"
            with zipfile.ZipFile(cap_zip, "w") as zf:
                zf.writestr("sub/", "")
                zf.writestr("sub/a.txt", "x" * 20)
                zf.writestr("sub/b.txt", "y" * 20)
            sources.extract_archive(cap_zip, root / "ok_zip")
            with mock.patch.object(sources, "MAX_ARCHIVE_MEMBERS", 2):
                with self.assertRaises(sources.SourceError):
                    sources.extract_archive(cap_zip, root / "z_cnt")
            with mock.patch.object(sources, "MAX_EXTRACT_BYTES", 10):
                with self.assertRaises(sources.SourceError):
                    sources.extract_archive(cap_zip, root / "z_sz")
            with mock.patch.object(Path, "is_relative_to", return_value=False):
                with self.assertRaises(sources.SourceError):
                    sources.extract_archive(cap_zip, root / "z_rel")

            # Tar directory entry + 3 files for count, size, negative size, sparse, extractfile=None, containment
            cap_tar = root / "cap.tar.gz"
            with tarfile.open(cap_tar, "w:gz") as tf:
                d_info = tarfile.TarInfo(name="sub")
                d_info.type = tarfile.DIRTYPE
                tf.addfile(d_info)
                for fname in ("sub/a.txt", "sub/b.txt", "sub/c.txt"):
                    payload = b"z" * 20
                    ti = tarfile.TarInfo(name=fname)
                    ti.size = len(payload)
                    tf.addfile(ti, io.BytesIO(payload))
            sources.extract_archive(cap_tar, root / "ok_tar")
            with mock.patch.object(sources, "MAX_ARCHIVE_MEMBERS", 2):
                with self.assertRaises(sources.SourceError):
                    sources.extract_archive(cap_tar, root / "t_cnt")
            with mock.patch.object(sources, "MAX_EXTRACT_BYTES", 25):
                with self.assertRaises(sources.SourceError):
                    sources.extract_archive(cap_tar, root / "t_sz")
            neg_member = tarfile.TarInfo(name="neg.txt")
            neg_member.size = -1
            with mock.patch.object(tarfile.TarFile, "next", side_effect=[neg_member, neg_member, None]):
                with self.assertRaises(sources.SourceError):
                    sources.extract_archive(cap_tar, root / "t_neg")
            gnu_sparse = tarfile.TarInfo(name="gnu_sparse.txt")
            gnu_sparse.type = tarfile.GNUTYPE_SPARSE
            with mock.patch.object(tarfile.TarFile, "next", side_effect=[gnu_sparse, gnu_sparse, None]):
                with self.assertRaises(sources.SourceError):
                    sources.extract_archive(cap_tar, root / "t_gnu_sparse")
            pax_sparse = tarfile.TarInfo(name="pax_sparse.txt")
            pax_sparse.pax_headers = {"GNU.sparse.major": "1"}
            with mock.patch.object(tarfile.TarFile, "next", side_effect=[pax_sparse, pax_sparse, None]):
                with self.assertRaises(sources.SourceError):
                    sources.extract_archive(cap_tar, root / "t_pax_sparse")
            with mock.patch.object(tarfile.TarFile, "extractfile", return_value=None):
                with self.assertRaises(sources.SourceError):
                    sources.extract_archive(cap_tar, root / "t_none")
            with mock.patch.object(Path, "is_relative_to", return_value=False):
                with self.assertRaises(sources.SourceError):
                    sources.extract_archive(cap_tar, root / "t_rel")

    def test_installer_detection_and_commands(self) -> None:
        with mock.patch("shutil.which", return_value="/usr/bin/uv"):
            self.assertEqual(sources.detect_installer("auto"), "uv")
            self.assertEqual(sources.detect_installer("uv"), "uv")
            self.assertEqual(sources.detect_installer("pip"), "pip")
        with mock.patch("shutil.which", return_value=None):
            self.assertEqual(sources.detect_installer("auto"), "pip")
            with self.assertRaises(sources.SourceError):
                sources.detect_installer("uv")

        p = Path("/tmp/pkg.whl")
        py = sys.executable
        # Install into the running interpreter (no `uv tool`/pipx: those create exe launchers).
        self.assertEqual(
            sources.build_install_cmd("uv", p, force=True),
            ["uv", "pip", "install", "--python", py, "--no-index", "--no-deps", "--reinstall", str(p)],
        )
        with mock.patch.object(sources, "_in_virtualenv", return_value=True):
            self.assertEqual(
                sources.build_install_cmd("pip", p, force=False),
                [py, "-m", "pip", "install", "--no-index", "--no-deps", "--disable-pip-version-check", str(p)],
            )
            self.assertEqual(
                sources.build_install_cmd("pip", p, force=True),
                [
                    py,
                    "-m",
                    "pip",
                    "install",
                    "--no-index",
                    "--no-deps",
                    "--disable-pip-version-check",
                    "--force-reinstall",
                    str(p),
                ],
            )
        with mock.patch.object(sources, "_in_virtualenv", return_value=False):
            self.assertEqual(
                sources.build_install_cmd("pip", p),
                [py, "-m", "pip", "install", "--no-index", "--no-deps", "--disable-pip-version-check", "--user", str(p)],
            )
        d = Path("/tmp/repo-tool")
        self.assertEqual(sources.build_install_cmd("uv", d), ["uv", "pip", "install", "--python", py, str(d)])
        with mock.patch.object(sources, "_in_virtualenv", return_value=True):
            self.assertEqual(sources.build_install_cmd("pip", d), [py, "-m", "pip", "install", str(d)])
        self.assertEqual(
            sources.build_uninstall_cmd("uv", "promptsuite-compact"), ["uv", "pip", "uninstall", "--python", py, "promptsuite-compact"]
        )
        self.assertEqual(sources.build_uninstall_cmd("pip", "promptsuite-compact"), [py, "-m", "pip", "uninstall", "-y", "promptsuite-compact"])
        cmd = sources.build_install_cmd("uv", p)
        self.assertEqual(cmd[:3], ["uv", "pip", "install"])  # never `uv tool install`
        self.assertNotIn("pipx", cmd)

    def test_pipx_is_never_used(self) -> None:
        p = Path("/tmp/promptsuite_compact-1.8.0-py3-none-any.whl")
        with mock.patch.object(sources.shutil, "which", return_value="/usr/bin/pipx"):
            self.assertNotIn("pipx", sources.build_install_cmd("pip", p, force=True)[0])
            self.assertNotIn("pipx", sources.build_uninstall_cmd("pip", "promptsuite-compact")[0])
