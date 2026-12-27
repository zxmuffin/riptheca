"""Component bootstrap and yt-dlp updater for Riptheca."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
import sys
import urllib.request
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Optional
from urllib.request import urlopen

from rich.console import Console

from core.interfaces import IConfig
from infra import themes as theme
from infra.binaries import binary_name
from infra import ytdlp_cli
from infra.atomic import replace_with_retry
from infra.config import read_float
from infra.retry import is_transient_http, retry_call
from infra.version import APP_NAME, APP_VERSION
from infra.setup_screen import (
    FETCHING,
    FINISHED,
    INSTALLING,
    SetupScreen,
)
from infra.rich_widgets import (
    StyledUpdaterBarColumn as _StyledUpdaterBarColumn,
    StyledUpdaterProgressColumn as _StyledUpdaterProgressColumn,
    UpdaterTimeColumn as _UpdaterTimeColumn,
)

logger = logging.getLogger(__name__)

YTDLP_RELEASE_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download"
YTDLP_SUMS_URL = f"{YTDLP_RELEASE_URL}/SHA2-256SUMS"
DOWNLOAD_TIMEOUT = 60
_INTERVAL_DEFAULT_HOURS = 24
# Component bootstrap retry/timeout constants (ADR 0013):
# internal, not user-configurable.
_DOWNLOAD_RETRY_ATTEMPTS = 3
_DOWNLOAD_RETRY_SLEEP_SECONDS = 2.0
_COMPONENT_CHECKSUM_TIMEOUT = 30.0
_DEFAULT_SETUP_HEADER = (
    f"{APP_NAME} v{APP_VERSION} | Preparing components…"
)

# ffmpeg sources: every entry resolves the latest build at runtime
# (release alias or GitHub `latest` release), never a pinned tag.
FFMPEG_ESSENTIALS_URL = (
    "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
)
FFMPEG_GYAND_RELEASE_API = (
    "https://api.github.com/repos/GyanD/codexffmpeg/releases/latest"
)
FFMPEG_BTBN_URL = (
    "https://github.com/BtbN/FFmpeg-Builds/releases/latest/download/"
    "ffmpeg-master-latest-win64-gpl.zip"
)




def ytdlp_url() -> str:
    """Return the platform-specific yt-dlp release asset URL."""
    if sys.platform == "win32":
        asset = "yt-dlp.exe"
    elif sys.platform == "darwin":
        asset = "yt-dlp_macos"
    else:
        asset = "yt-dlp_linux"
    return f"{YTDLP_RELEASE_URL}/{asset}"


def _version_tuple(s: str) -> tuple:
    """Normalise a version string into a comparable ``tuple[int, ...]``.

    ``"2024.10.1"`` -> ``(2024, 10, 1)`` so that numeric comparison is
    used instead of lexicographic string ordering (fix D7).

    Non-numeric segments contribute their leading digits, or ``0`` when
    they hold none (``"2026.10.26rc1"`` -> ``(2026, 10, 26)``).  Empty
    input yields ``()``, which sorts below every real version.  The
    result is always ``tuple[int, ...]``: the old ``(s,)`` fallback made
    tuple comparison raise ``TypeError`` (backlog B-3).
    """
    if not s:
        return ()
    parts: list[int] = []
    for segment in str(s).split("."):
        digits = ""
        for char in segment.strip():
            if not char.isdigit():
                break
            digits += char
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


class Updater:
    """Ensure required binaries exist and keep yt-dlp up to date."""

    def __init__(
        self,
        bin_dir: str = "bin",
        console: Optional[Console] = None,
        confirm: Optional[Callable[[str], bool]] = None,
        config: Optional[IConfig] = None,
    ) -> None:
        self.bin_dir = Path(bin_dir)
        self.console = console or Console()
        self._confirm = confirm
        self.config = config
        self._version_cache: str | None = None
        self._screen: SetupScreen | None = None
        self.last_failure_message = ""

    # -- public API -------------------------------------------------
    def ensure_components(self, header: str | None = None) -> bool:
        self.bin_dir.mkdir(parents=True, exist_ok=True)
        self._cleanup_stale_staging()
        self.last_failure_message = ""
        missing: list[str] = []
        if not (self.bin_dir / binary_name("yt-dlp")).exists():
            missing.append("yt-dlp")
        if not (self.bin_dir / binary_name("ffmpeg")).exists() or not (
            self.bin_dir / binary_name("ffprobe")
        ).exists():
            missing.append("ffmpeg+ffprobe")
        if not (self.bin_dir / binary_name("node")).exists():
            missing.append("node.js")
        if not missing:
            return True
        prompt = f"Missing components: {', '.join(missing)}. Download?"
        if not self._ask(prompt):
            return False
        self._screen = SetupScreen(
            self.console,
            missing,
            header=header or _DEFAULT_SETUP_HEADER,
        )
        failures: list[tuple[str, str]] = []
        try:
            with self._screen, ThreadPoolExecutor(
                max_workers=len(missing),
                thread_name_prefix="component",
            ) as pool:
                futures = {
                    pool.submit(self._install_component, name): name
                    for name in missing
                }
                for future in as_completed(futures):
                    name = futures[future]
                    try:
                        future.result()
                    except Exception as exc:  # noqa: BLE001
                        failures.append((name, str(exc)))
        except Exception as exc:  # noqa: BLE001 - screen/pool failure
            failures.append((", ".join(missing), str(exc)))
        finally:
            self._screen = None
        if failures:
            self._report_failures(failures)
            return False
        return True

    def _install_component(self, component: str) -> None:
        """Install one missing component in the calling (worker) thread."""
        screen = self._screen
        if screen is not None:
            screen.set_phase(component, FETCHING)
        if component == "yt-dlp":
            self._download_verified_ytdlp(
                self.bin_dir / binary_name("yt-dlp"),
                label="yt-dlp",
            )
        elif component == "ffmpeg+ffprobe":
            self._install_ffmpeg()
        elif component == "node.js":
            self._install_node()
        if screen is not None:
            screen.set_phase(component, FINISHED)

    def _report_failures(self, failures: list[tuple[str, str]]) -> None:
        """Print an actionable per-component failure report."""
        error_style = theme.LOG_LEVEL_STYLES.get("error", "red")
        lines: list[str] = []
        for name, reason in failures:
            self.console.print(
                f"Failed to download {name}: {reason}",
                style=error_style,
            )
            hint = self._manual_install_hint(name)
            self.console.print(hint, style=theme.TEXT_DIM_STYLE)
            lines.append(f"Failed to download {name}.\n{hint}")
        self.last_failure_message = "\n".join(lines)

    def _manual_install_hint(self, component: str) -> str:
        """Tell the user which files to drop into bin/ manually."""
        files = {
            "yt-dlp": [binary_name("yt-dlp")],
            "ffmpeg+ffprobe": [
                binary_name("ffmpeg"),
                binary_name("ffprobe"),
            ],
            "node.js": [binary_name("node")],
        }.get(component, [])
        if files:
            target = f"Place {', '.join(files)} into"
        else:
            target = "Place the required files into"
        return (
            f"{target} {self.bin_dir.resolve()} manually "
            f"and restart {APP_NAME}."
        )

    def check_ytdlp_update(self) -> bool:
        if self.config is not None and not self.config.get(
            "ytdlp_check_for_updates", True
        ):
            return False
        if self._recently_checked():
            return False
        local = self.bin_dir / binary_name("yt-dlp")
        if not local.exists():
            return False
        local_version = self._cached_version_of(local)
        if not local_version:
            return False
        remote_version = self._latest_ytdlp_tag()
        if not remote_version:
            return False
        # Semantic (numeric) comparison, not lexicographic (fix D7).
        if _version_tuple(remote_version) <= _version_tuple(local_version):
            self._save_last_check()
            return False
        prompt = (
            f"yt-dlp update available "
            f"({local_version} → {remote_version}). Update?"
        )
        if not self._ask(prompt):
            self._save_last_check()
            return False
        # Keep the executable suffix so the temp file stays runnable.
        temp = local.with_name(local.stem + ".update" + local.suffix)
        self._screen = SetupScreen(
            self.console,
            ["yt-dlp update"],
            header=_DEFAULT_SETUP_HEADER,
        )
        try:
            with self._screen:
                self._screen.set_phase("yt-dlp update", FETCHING)
                self._download_verified_ytdlp(
                    temp, label="yt-dlp update"
                )
                self._screen.set_phase("yt-dlp update", FINISHED)
            if not self._validate_ytdlp(temp):
                raise RuntimeError(
                    "Downloaded binary failed validation"
                )
            self._atomic_replace(temp, local)
            self._version_cache = None
            self._save_last_check()
            return True
        except Exception as exc:  # noqa: BLE001
            self.console.print(
                f"yt-dlp update failed: {exc}",
                style=theme.LOG_LEVEL_STYLES.get("warning", "yellow"),
            )
            temp.unlink(missing_ok=True)
            return False
        finally:
            self._screen = None

    def get_ytdlp_version(self) -> str:
        """Return installed yt-dlp version, or a status marker."""
        exe = self.bin_dir / binary_name("yt-dlp")
        if not exe.exists():
            return "not installed"
        return self._cached_version_of(exe) or "unknown"

    # -- prompts / config -------------------------------------------
    def _ask(self, prompt: str) -> bool:
        if self._confirm is not None:
            try:
                return bool(self._confirm(prompt))
            except Exception as exc:  # noqa: BLE001
                logger.warning("Confirmation callback failed: %s", exc)
                return False
        try:
            answer = input(prompt).strip().lower()
        except EOFError:
            return False
        return answer in ("y", "yes")

    def _recently_checked(self) -> bool:
        if self.config is None:
            return False
        raw = self.config.get("ytdlp_last_check")
        if not raw:
            return False
        try:
            last = datetime.fromisoformat(raw)
        except (TypeError, ValueError):
            return False
        hours = read_float(
            self.config, "update_interval_hours",
            float(_INTERVAL_DEFAULT_HOURS),
        )
        return datetime.now() - last < timedelta(hours=hours)

    # -- retry / atomic helpers ------------------------------------
    def _download_retry_attempts(self) -> int:
        return _DOWNLOAD_RETRY_ATTEMPTS

    def _download_retry_sleep_seconds(self) -> float:
        return _DOWNLOAD_RETRY_SLEEP_SECONDS

    def _component_checksum_timeout(self) -> float:
        return _COMPONENT_CHECKSUM_TIMEOUT

    @staticmethod
    def _atomic_replace(
        src: Path,
        dst: Path,
        attempts: int = 4,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        """os.replace with retry; logic lives in infra.atomic."""
        replace_with_retry(src, dst, attempts=attempts, sleep=sleep)

    def _save_last_check(self) -> None:
        if self.config is None:
            return
        try:
            self.config.set("ytdlp_last_check", datetime.now().isoformat())
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to save last_check: %s", exc)

    def _cleanup_stale_staging(self) -> None:
        """Remove staging files left by an interrupted download."""
        for pattern in (".*.tmp", ".*.tmp.exe", "*.update.*"):
            for stale in self.bin_dir.glob(pattern):
                try:
                    stale.unlink()
                except OSError as exc:
                    logger.warning(
                        "Cannot remove stale file %s: %s", stale, exc
                    )
                else:
                    logger.info("Removed stale file %s", stale)

    # -- downloads --------------------------------------------------
    def _download_file(self, url: str, dest: Path, label: str) -> None:
        dest = Path(dest)
        # Unique staging name: a fixed "<dest>.tmp" collides with a
        # second updater process or a stale file from a killed run.
        tmp = dest.with_name(
            f".{dest.name}.{os.getpid()}-{uuid.uuid4().hex[:8]}.tmp"
        )
        req = urllib.request.Request(
            url, headers={"User-Agent": "Mozilla/5.0"}
        )
        try:
            total = 0
            written = 0
            with urlopen(req, timeout=DOWNLOAD_TIMEOUT) as response, open(
                tmp, "wb"
            ) as fh:
                total = int(response.headers.get("Content-Length", 0) or 0)
                if self._screen is not None:
                    self._screen.set_total(label, total)
                while chunk := response.read(65536):
                    fh.write(chunk)
                    written += len(chunk)
                    if self._screen is not None:
                        self._screen.advance(label, len(chunk))
                if self._screen is not None:
                    self._screen.set_phase(label, INSTALLING)
            if total and written != total:
                raise RuntimeError(
                    f"Incomplete download for {label}: "
                    f"{written}/{total} bytes"
                )
            self._atomic_replace(tmp, dest)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise

    def _download_with_retry(
        self, url: str, dest: Path, label: str
    ) -> None:
        """Download with retry on transient HTTP errors."""
        attempts = self._download_retry_attempts()
        delay = self._download_retry_sleep_seconds()
        retry_call(
            lambda: self._download_file(url, dest, label),
            attempts=attempts,
            base_delay=delay,
            retry_if=is_transient_http,
        )

    def _download_verified_ytdlp(self, dest: Path, label: str) -> None:
        url = ytdlp_url()
        expected = self._fetch_expected_sha256_retry(Path(url).name)
        if not expected:
            raise RuntimeError(f"Checksum list unavailable for {label}")
        self._download_with_retry(url, dest, label=label)
        self._verify_sha256(Path(dest), expected, label=label)

    @staticmethod
    def _verify_sha256(path: Path, expected: str, label: str = "file") -> None:
        path = Path(path)
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        if actual.lower() != expected.lower():
            path.unlink(missing_ok=True)
            raise RuntimeError(
                f"Checksum mismatch for {label}: {actual} != {expected}"
            )

    @staticmethod
    def _parse_sums(text: str) -> dict[str, str]:
        sums: dict[str, str] = {}
        for line in text.splitlines():
            parts = line.split()
            if len(parts) >= 2:
                sums[parts[-1].lstrip("*")] = parts[0]
        return sums

    @classmethod
    def _fetch_expected_sha256(
        cls, asset_name: str, timeout: float = 15,
    ) -> Optional[str]:
        req = urllib.request.Request(
            YTDLP_SUMS_URL, headers={"User-Agent": "Riptheca/3.0"}
        )
        try:
            with urlopen(req, timeout=timeout) as resp:
                text = resp.read().decode("utf-8")
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to fetch yt-dlp checksums: %s", exc)
            return None
        return cls._parse_sums(text).get(asset_name)

    def _fetch_expected_sha256_retry(
        self, asset_name: str
    ) -> Optional[str]:
        timeout = self._component_checksum_timeout()
        attempts = self._download_retry_attempts()
        delay = self._download_retry_sleep_seconds()
        try:
            return retry_call(
                lambda: self._fetch_expected_sha256(
                    asset_name, timeout=timeout
                ),
                attempts=attempts,
                base_delay=delay,
                retry_if=is_transient_http,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Failed to fetch yt-dlp checksums after retries: %s", exc
            )
            return None

    @classmethod
    def _fetch_node_sums(
        cls, lts: str, asset_name: str, timeout: float = 15,
    ) -> Optional[str]:
        sums_url = f"https://nodejs.org/dist/{lts}/SHASUMS256.txt"
        req = urllib.request.Request(
            sums_url, headers={"User-Agent": "Riptheca/3.0"}
        )
        try:
            with urlopen(req, timeout=timeout) as resp:
                text = resp.read().decode("utf-8")
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to fetch node.js checksums: %s", exc)
            return None
        return cls._parse_sums(text).get(asset_name)

    def _fetch_node_sums_retry(
        self, lts: str, asset_name: str
    ) -> Optional[str]:
        timeout = self._component_checksum_timeout()
        attempts = self._download_retry_attempts()
        delay = self._download_retry_sleep_seconds()
        try:
            return retry_call(
                lambda: self._fetch_node_sums(
                    lts, asset_name, timeout=timeout
                ),
                attempts=attempts,
                base_delay=delay,
                retry_if=is_transient_http,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Failed to fetch node.js checksums after retries: %s", exc
            )
            return None

    def _install_ffmpeg(self) -> None:
        if sys.platform != "win32":
            raise RuntimeError(
                "ffmpeg auto-install is supported on Windows only; "
                "place ffmpeg and ffprobe into bin/ manually"
            )
        errors: list[str] = []
        for name, resolve in self._ffmpeg_sources():
            zip_path = self.bin_dir / "_ffmpeg.zip"
            try:
                self._download_with_retry(
                    resolve(), zip_path, label="ffmpeg+ffprobe"
                )
                self._extract_ffmpeg_zip(zip_path)
                return
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{name}: {exc}")
                logger.warning(
                    "ffmpeg+ffprobe source %s failed: %s", name, exc
                )
            finally:
                zip_path.unlink(missing_ok=True)
        raise RuntimeError(
            "all sources failed (" + "; ".join(errors) + ")"
        )

    def _ffmpeg_sources(
        self,
    ) -> list[tuple[str, Callable[[], str]]]:
        """Return the ordered ffmpeg mirror chain (latest at runtime)."""
        return [
            ("gyan.dev", lambda: FFMPEG_ESSENTIALS_URL),
            (
                "github GyanD/codexffmpeg",
                self._resolve_gyand_ffmpeg_url,
            ),
            ("github BtbN/FFmpeg-Builds", lambda: FFMPEG_BTBN_URL),
        ]

    @staticmethod
    def _resolve_gyand_ffmpeg_url() -> str:
        """Resolve the newest essentials zip on the GyanD GitHub mirror."""
        req = urllib.request.Request(
            FFMPEG_GYAND_RELEASE_API,
            headers={"User-Agent": "Riptheca/3.0"},
        )
        with urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode())
        for asset in data.get("assets", []):
            name = str(asset.get("name", ""))
            url = asset.get("browser_download_url", "")
            if (
                name.startswith("ffmpeg-")
                and name.endswith("-essentials_build.zip")
                and url
            ):
                return str(url)
        raise RuntimeError("no essentials zip in GyanD latest release")

    def _extract_ffmpeg_zip(self, zip_path: Path) -> None:
        """Stage both binaries, require both, then replace atomically."""
        wanted = {
            f"bin/{binary_name('ffmpeg')}": binary_name("ffmpeg"),
            f"bin/{binary_name('ffprobe')}": binary_name("ffprobe"),
        }
        staged: dict[str, Path] = {}
        try:
            with zipfile.ZipFile(zip_path, "r") as zf:
                for info in zf.infolist():
                    for suffix, out_name in wanted.items():
                        if info.filename.endswith(suffix):
                            tmp = self.bin_dir / (
                                f".{out_name}."
                                f"{uuid.uuid4().hex[:8]}.tmp.exe"
                            )
                            tmp.write_bytes(zf.read(info))
                            staged[out_name] = tmp
            missing = sorted(set(wanted.values()) - set(staged))
            if missing:
                raise RuntimeError(
                    "archive is missing " + ", ".join(missing)
                )
            for out_name, tmp in staged.items():
                if not self._validate_ffmpeg_binary(tmp):
                    raise RuntimeError(
                        f"Downloaded {out_name} failed validation"
                    )
            for out_name, tmp in staged.items():
                self._atomic_replace(tmp, self.bin_dir / out_name)
        finally:
            for tmp in staged.values():
                tmp.unlink(missing_ok=True)

    def _install_node(self) -> None:
        if sys.platform != "win32":
            raise RuntimeError(
                "node.js auto-install is supported on Windows only; "
                "place node into bin/ manually"
            )
        lts = "v22.11.0"
        try:
            with urlopen(
                "https://nodejs.org/dist/index.json", timeout=10
            ) as resp:
                versions = json.loads(resp.read().decode())
            lts = next(
                v["version"] for v in versions if v.get("lts")
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "node version lookup failed (%s); pinning v22.11.0", exc,
            )
        asset = f"node-{lts}-win-x64.zip"
        url = f"https://nodejs.org/dist/{lts}/{asset}"
        expected = self._fetch_node_sums_retry(lts, asset)
        if not expected:
            raise RuntimeError("Checksum list unavailable for node.js")
        zip_path = self.bin_dir / "_node.zip"
        self._download_with_retry(url, zip_path, label="node.js")
        self._verify_sha256(zip_path, expected, label="node.js")
        out_name = binary_name("node")
        tmp: Optional[Path] = None
        try:
            with zipfile.ZipFile(zip_path, "r") as zf:
                for info in zf.infolist():
                    if info.filename.endswith("node.exe"):
                        tmp = self.bin_dir / (
                            f".{out_name}."
                            f"{uuid.uuid4().hex[:8]}.tmp.exe"
                        )
                        tmp.write_bytes(zf.read(info))
                        break
            if tmp is None:
                raise RuntimeError("node.exe not found in archive")
            if not self._validate_node(tmp):
                raise RuntimeError(
                    "Downloaded node.exe failed validation"
                )
            self._atomic_replace(tmp, self.bin_dir / out_name)
        finally:
            zip_path.unlink(missing_ok=True)
            if tmp is not None:
                tmp.unlink(missing_ok=True)

    @staticmethod
    def _validate_ytdlp(exe: Path) -> bool:
        """Verify a downloaded yt-dlp binary runs with production flags.

        Uses ``ytdlp_cli.base_args`` so the canary exercises the same
        invocation shape production uses — a new binary that fails with
        ``--js-runtime node`` (present in bin_dir) is rejected at install
        time, not at the first real download.
        """
        args = [str(exe)] + ytdlp_cli.base_args(exe.parent) + ["--version"]
        try:
            proc = subprocess.run(
                args,
                capture_output=True,
                text=True,
                timeout=15,
            )
            return proc.returncode == 0
        except Exception:  # noqa: BLE001
            return False

    @staticmethod
    def _validate_node(exe: Path) -> bool:
        """Verify a downloaded node.js binary runs."""
        try:
            proc = subprocess.run(
                [str(exe), "--version"],
                capture_output=True,
                text=True,
                timeout=15,
            )
            return proc.returncode == 0
        except Exception:  # noqa: BLE001
            return False

    @staticmethod
    def _validate_ffmpeg_binary(exe: Path) -> bool:
        """Verify a downloaded ffmpeg/ffprobe binary runs."""
        try:
            proc = subprocess.run(
                [str(exe), "-version"],
                capture_output=True,
                text=True,
                timeout=15,
            )
            return proc.returncode == 0
        except Exception:  # noqa: BLE001
            return False

    def _cached_version_of(self, exe: Path) -> str:
        """Return yt-dlp version, reusing an instance-level cache."""
        if self._version_cache is None:
            self._version_cache = self._version_of(exe)
        return self._version_cache

    @staticmethod
    def _version_of(exe: Path) -> str:
        try:
            result = subprocess.run(
                [str(exe), "--version"],
                capture_output=True,
                text=True,
                timeout=15,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("yt-dlp --version failed: %s", exc)
            return ""
        if result.returncode != 0:
            logger.warning("yt-dlp --version exited %s", result.returncode)
            return ""
        return (result.stdout or "").strip()

    @staticmethod
    def _latest_ytdlp_tag() -> str:
        try:
            req = urllib.request.Request(
                "https://api.github.com/repos/yt-dlp/"
                "yt-dlp/releases/latest",
                headers={"User-Agent": "Riptheca/3.0"},
            )
            with urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode())
            return data.get("tag_name", "")
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to fetch yt-dlp latest tag: %s", exc)
            return ""
