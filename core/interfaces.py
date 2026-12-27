"""Abstract interfaces (ports) for Riptheca."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Callable, List, Optional, Set, Tuple

from core.failures import FailureCategory
from core.models import DownloadJob, DownloadMode, ReleaseGroup


class IConfig(ABC):
    """Read/write access to configuration values."""

    @abstractmethod
    def get(self, key: str, default: Any = None) -> Any:
        """Return the configuration value for key, or default."""

    @abstractmethod
    def set(self, key: str, value: Any) -> None:
        """Store a configuration value."""


class ISorter(ABC):
    """Resolves a DownloadJob's output path and filename."""

    @abstractmethod
    def resolve(self, job: DownloadJob) -> DownloadJob:
        """Return a copy of job with output_dir and filename_template filled."""


class IProgressReporter(ABC):
    """Reports task progress to a UI or log."""

    @abstractmethod
    def start_task(
        self, task_id: str, title: str,
        *, scope_id: str | None = None,
    ) -> None:
        """Register a new file row, optionally owned by a scope."""

    @abstractmethod
    def update_task(self, task_id: str, percent: float) -> None:
        """Update task completion percentage."""

    @abstractmethod
    def finish_task(
        self, task_id: str, *, outcome: str = "done",
    ) -> None:
        """Mark a task as finished, failed or cancelled."""

    def begin_scope(
        self,
        scope_id: str,
        label: str,
        total: int | None = None,
    ) -> None:
        """Register a task-level scope (no-op by default)."""
        pass

    def update_scope(
        self,
        scope_id: str,
        *,
        label: str | None = None,
        total: int | None = None,
        done: int | None = None,
        failed: int | None = None,
        phase: str | None = None,
    ) -> None:
        """Update a scope's counters (no-op by default)."""
        pass

    def end_scope(
        self,
        scope_id: str,
        *,
        failed: int | None = None,
        phase: str = "done",
    ) -> None:
        """Close a scope (no-op by default)."""
        pass

    def retire_finished(self) -> None:
        """Drop finished scope and file rows (no-op by default).

        Called when a user-prompted retry starts a new attempt: the
        previous attempt's failure counters must not stay on screen
        next to the retry.
        """
        pass

    @abstractmethod
    def log(
        self,
        level: str,
        message: str,
        style: str | None = None,
    ) -> None:
        """Emit a log message.

        ``style`` is a resolved Rich style string (e.g. ``theme.PROMPT_INPUT_STYLE``).
        ``None`` falls back to the level's default style.
        """

    @abstractmethod
    def ask_yn(
        self,
        question: str,
        shutdown_event: Any,
        default: bool = False,
        hint: str | None = None,
        ack: str | None = None,
    ) -> bool:
        """Show a yes/no prompt and return the answer.

        ``default`` is used for a bare Enter; Esc always means no;
        only Enter and Esc are accepted as answers.
        ``hint`` replaces the generated ``[Enter = ... / Esc = ...]``
        suffix so the caller can spell out what each key does.
        ``ack`` names the prompt (``"Retry"`` / ``"Resume"``); when
        set, the question line is replaced by ``<ack> > Confirmed``
        or ``<ack> > Discarded`` once the answer is read.
        Returns True for yes, False for no, shutdown, or when the
        implementation has no interactive surface.
        """

    def set_stats(
        self,
        *,
        planned: int | None = None,
        done: int | None = None,
        failed: int | None = None,
        active: int | None = None,
    ) -> None:
        """Update batch stats counters (no-op by default).

        ``active`` is the number of unfinished batch tasks; ``0``
        means the batch is settled and the window title may show
        100% even if some planned items never reported completion.
        """
        pass

    def signal_completion(self) -> None:
        """Notify that every batch task finished (no-op by default)."""
        pass


class IResolver(ABC):
    """Resolves URLs into release groups."""

    @abstractmethod
    def resolve(
        self,
        url: str,
        mode: DownloadMode,
        quality: str,
        *,
        video_sort: Optional[str] = None,
        context_artist: Optional[str] = None,
        release_filter: Optional[str] = None,
    ) -> List[ReleaseGroup]:
        """Resolve a URL into one or more release groups.

        ``release_filter`` is a closed-set release type (see
        ``ReleaseType``) that narrows a YT Music artist catalog;
        every other URL ignores it.
        """

    def enrich_video(self, url: str) -> dict:
        """Enrich metadata for a single video; no-op by default."""
        return {}


class IDownloader(ABC):
    """Downloads media for jobs and release groups."""

    @abstractmethod
    def download(self, job: DownloadJob, progress_reporter: IProgressReporter) -> str:
        """Download a single job and return the resulting file path."""

    @abstractmethod
    def download_group_resilient(
        self,
        group: ReleaseGroup,
        progress_reporter: IProgressReporter,
        on_job_complete: Optional[
            Callable[[DownloadJob, str], None]
        ] = None,
        on_job_failed: Optional[
            Callable[[DownloadJob, str, FailureCategory], None]
        ] = None,
    ) -> Tuple[
        List[str], List[Tuple[DownloadJob, str, FailureCategory]]
    ]:
        """Download a group; collect per-job failures instead of raising."""

    @abstractmethod
    def stop(self) -> None:
        """Request cancellation of the current download."""

    @abstractmethod
    def is_stopped(self) -> bool:
        """Return True if stop() has been called on this downloader."""

    @abstractmethod
    def drain(self) -> None:
        """Stop starting new downloads; in-flight ones finish."""

    @abstractmethod
    def is_draining(self) -> bool:
        """Return True after drain() was requested."""


class IMetadataInjector(ABC):
    """Writes metadata tags into downloaded files."""

    @abstractmethod
    def inject(self, file_path: str, job: DownloadJob) -> None:
        """Inject job metadata into the file at file_path."""

    def read_title(self, file_path: str) -> str | None:
        """Return the title tag already present in the file.

        Concrete-by-default, like ``IProgressReporter.set_stats``:
        an implementation that cannot read tags keeps working and
        reports None instead of breaking instantiation.
        """
        return None


class IThumbnailManager(ABC):
    """Fetches, converts and embeds cover images."""

    @abstractmethod
    def get_or_fetch(self, url: str, force_crop: bool = False) -> Optional[bytes]:
        """Return cached thumbnail bytes, downloading them if needed."""

    @abstractmethod
    def convert_to_png(self, image_bytes: bytes) -> bytes:
        """Convert arbitrary image bytes to PNG."""

    @abstractmethod
    def crop_to_square(self, image_bytes: bytes) -> bytes:
        """Crop image bytes to a square."""

    @abstractmethod
    def embed_into_file(self, file_path: str, thumbnail_bytes: bytes) -> None:
        """Embed a thumbnail into a media file."""

    @abstractmethod
    def save_as_png(self, dir_path: str, thumbnail_bytes: bytes) -> str:
        """Save a thumbnail as cover.png inside dir_path."""

    @abstractmethod
    def cleanup_cache(self, max_size_mb: int = 200) -> None:
        """Trim the thumbnail cache to max_size_mb."""


# Sentinel default: process() must fetch the thumbnail itself when the
# caller did not pre-fetch one (legacy single-call path).
NO_THUMBNAIL_PREFETCH: Any = object()


class IPostProcessor(ABC):
    """Post-processing pipeline entry point."""

    @abstractmethod
    def fetch_thumbnail(self, job: DownloadJob) -> Optional[bytes]:
        """Fetch (or reuse cached) thumbnail bytes for job.

        Intended to be called OUTSIDE any caller lock so network I/O
        never serializes registry mutation.
        """

    def actual_title(self, file_path: str) -> str | None:
        """Return the title the download itself carried, if any.

        Concrete-by-default, like ``IMetadataInjector.read_title``:
        a processor that cannot probe tags reports None instead of
        breaking instantiation or spec'd mocks.
        """
        return None

    @abstractmethod
    def process(
        self,
        file_path: str,
        job: DownloadJob,
        saved_covers: Set[str],
        thumbnail: Any = NO_THUMBNAIL_PREFETCH,
    ) -> None:
        """Run metadata, cover and cleanup steps for a downloaded file.

        ``thumbnail`` is the bytes returned by :meth:`fetch_thumbnail`.
        When omitted (sentinel), the processor fetches it itself.
        """

    @abstractmethod
    def write_group_cover(
        self, group: ReleaseGroup, output_dir: str
    ) -> Optional[str]:
        """Write the container cover into output_dir.

        The container (playlist/release) art is authoritative;
        a track's own art only ever reaches that track's tags.
        Returns the written path or None when the group carries no
        usable art. I/O and image errors are logged, not raised.
        """

    @abstractmethod
    def cleanup_cache(self) -> None:
        """Clear post-processing caches."""
