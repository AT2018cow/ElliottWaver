"""Install portable batches independently from single-symbol publication."""

import fcntl
import hashlib
import json
import re
import tempfile
from datetime import UTC, datetime
from html import escape
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, TypeAdapter, field_validator

from elliottwaver.schemas.multi_index import Batch, Record
from elliottwaver.util import atomic_write, canonical_json, package_source_digest
from elliottwaver.visualization.multi_index import html, text_report


class CatalogEntry(Record):
    identity: str = Field(pattern="^(default|[a-f0-9]{32}|temp-[a-f0-9]{64})$")
    title: str
    checksum: str = Field(pattern="^[0-9a-f]{64}$")
    mode: Literal["LIVE", "FROZEN_DATA_REPLAY", "混合来源", "历史原件汇编"]
    cutoff: str
    visible: str
    code: int = Field(ge=0, le=3)

    @field_validator("cutoff", "visible")
    @classmethod
    def aware(cls, value: str) -> str:
        if datetime.fromisoformat(value).tzinfo is None:
            raise ValueError("批次时间缺少时区")
        return value


CATALOG = TypeAdapter(dict[Annotated[str, Field(pattern="^[0-9a-f]{32}$")], CatalogEntry])


def checksum(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Archive:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.base = self.root / "multi"

    def _local(self, path: Path) -> Path:
        if not path.resolve().is_relative_to(self.root):
            raise ValueError("报告路径越界")
        return path

    def entries(self) -> dict:
        path = self._local(self.base / "catalog.json")
        if not path.exists():
            return {}
        try:
            return CATALOG.dump_python(CATALOG.validate_json(path.read_bytes(), strict=True))
        except ValueError as exc:
            raise ValueError("多指数目录损坏，无法核验批次记录") from exc

    def folder(self, key: str) -> Path:
        if not re.fullmatch("[0-9a-f]{32}", key):
            raise ValueError("批次 ID 无效")
        return self._local(self.base / "runs" / key)

    def load(self, key: str, *, record: dict | None = None) -> Batch:
        record = record or self.entries().get(key)
        if not record:
            raise ValueError("无此批次")
        folder = self.folder(key)
        manifest = self._local(folder / "manifest.json")
        if not manifest.is_file() or checksum(manifest) != record["checksum"]:
            raise ValueError("清单摘要错误")
        data = json.loads(manifest.read_bytes())
        if set(data["files"]) != {"summary.json", "index.html", "report.md"} or any(
            not self._local(folder / name).is_file() or checksum(folder / name) != sha
            for name, sha in data["files"].items()
        ):
            raise ValueError("批次文件损坏")
        b = Batch.model_validate_json((folder / "summary.json").read_bytes())
        if (b.run_id, b.identity, b.mode, b.cutoff.isoformat()) != (
            key,
            record["identity"],
            record["mode"],
            record["cutoff"],
        ):
            raise ValueError("批次身份不匹配")
        return b

    def latest(self, identity: str, mode: str, before: datetime | None = None) -> Batch | None:
        eligible = [
            (datetime.fromisoformat(v["cutoff"]), k, v)
            for k, v in self.entries().items()
            if v["identity"] == identity
            and v["mode"] == mode
            and (
                before is None
                or datetime.fromisoformat(v["visible"]) <= before
                and datetime.fromisoformat(v["cutoff"]) <= before
            )
        ]
        if not eligible:
            return None
        _, key, record = max(eligible, key=lambda v: (v[0], v[2]["visible"]))
        return self.load(key, record=record)

    def install(self, b: Batch) -> Path:
        folder = self.folder(b.run_id)
        folder.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=self.base) as td:
            stage = Path(td)
            files = {
                "summary.json": b.model_dump_json(),
                "report.md": text_report(b, markdown=True),
                "index.html": html(b, folder, self.root),
            }
            for name, content in files.items():
                atomic_write(stage / name, content)
            Batch.model_validate_json((stage / "summary.json").read_bytes())
            manifest = dict(
                version="1",
                render="board-1",
                source=package_source_digest(),
                id=b.run_id,
                started=b.started,
                finished=b.finished,
                cutoff=b.cutoff,
                members=b.members,
                previous=b.previous_id,
                mode=b.mode,
                config=b.config_hash,
                selection=b.selection_hash,
                inputs=b.inputs,
                counts=b.counts,
                groups=b.groups,
                exit_code=b.exit_code,
                files={name: checksum(stage / name) for name in files},
            )
            atomic_write(stage / "manifest.json", canonical_json(manifest))
            with self._local(self.base / ".lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                index = self.entries()
                if b.run_id in index or folder.exists():
                    raise ValueError("批次已存在")
                stage.rename(folder)
                record = dict(
                    identity=b.identity,
                    title=b.title,
                    checksum=checksum(folder / "manifest.json"),
                    mode=b.mode,
                    cutoff=b.cutoff.isoformat(),
                    visible=datetime.now(UTC).isoformat(),
                    code=b.exit_code,
                )
                self.load(b.run_id, record=record)
                index[b.run_id] = record
                # The catalog is the commit point. Save prior pages before replacing
                # either one so a failed group/root/catalog write can be rolled back.
                with tempfile.TemporaryDirectory(dir=self.base) as backup:
                    pages = [self._local(self.root / "index.html")]
                    if re.fullmatch("[a-f0-9]{32}", b.identity):
                        pages.append(self._local(self.base / "groups" / b.identity / "index.html"))
                    prior = {}
                    try:
                        CATALOG.validate_python(index, strict=True)
                        if b.mode == "LIVE":
                            for i, page in enumerate(pages):
                                saved = Path(backup) / str(i)
                                if page.exists():
                                    saved.hardlink_to(page)
                                prior[page] = saved
                            self._publish(index, b)
                        atomic_write(self.base / "catalog.json", canonical_json(index))
                    except Exception:
                        for page, saved in prior.items():
                            if saved.exists():
                                saved.replace(page)
                            else:
                                page.unlink(missing_ok=True)
                        folder.rename(stage)
                        raise
        return folder

    def rebuild(self) -> None:
        """Refresh only verified indexes, without touching individual issuance."""
        if not any(v["mode"] == "LIVE" for v in self.entries().values()):
            raise ValueError("尚无批次")
        with self._local(self.base / ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            index = self.entries()
            for identity in {v["identity"] for v in index.values() if v["mode"] == "LIVE"}:
                if b := self.latest(identity, "LIVE"):
                    self._publish(index, b)

    def _publish(self, index: dict, b: Batch) -> None:
        records = sorted(
            [(k, v) for k, v in index.items() if v["mode"] == "LIVE"],
            key=lambda item: (datetime.fromisoformat(item[1]["cutoff"]), item[1]["visible"]),
            reverse=True,
        )
        latest = {}
        for k, v in records:
            latest.setdefault(v["identity"], k)
        if latest[b.identity] != b.run_id:
            return

        def page(batch, folder):
            older = next(
                (k for k, v in records if v["identity"] == batch.identity and v["code"] < 2), None
            )
            links = []
            if older and batch.exit_code >= 2:
                links.append((older, "本次失败 · 上次可用报告"))
            if folder == self.root:
                links.extend((k, index[k]["title"]) for k in list(latest.values())[:12])
            prefix = "multi/" if folder == self.root else "../../"
            nav = "　".join(
                f'<a href="{prefix}runs/{self.folder(k).name}/index.html">{escape(title)}</a>'
                for k, title in links
            )
            atomic_write(self._local(folder / "index.html"), html(batch, folder, self.root, nav))

        if b.identity != "default" and not b.identity.startswith("temp-"):
            page(b, self.base / "groups" / b.identity)
        root_id = latest.get("default", records[0][0])
        page(b if root_id == b.run_id else self.load(root_id), self.root)
