"""Local index collections, independent of individual brief defaults."""

import fcntl
import re
from pathlib import Path
from typing import Literal
from uuid import uuid4

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from elliottwaver.cli.daily import INDEX_NAMES, daily_config_path, daily_instrument
from elliottwaver.config import Settings, load_settings
from elliottwaver.errors import InputError
from elliottwaver.util import atomic_write, digest


def label(name: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9一-鿿][A-Za-z0-9一-鿿_-]{0,63}", name) or name.lower() in {
        "default",
        "runs",
        "groups",
        "multi",
        "index",
        "all",
        "默认",
    }:
        raise InputError(f"名称无效或保留 · {name!r}")
    return name


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Group(Strict):
    identity: str = Field(default_factory=lambda: uuid4().hex, pattern="^[a-f0-9]{32}$")
    members: list[str] = Field(min_length=1)
    benchmark: str | None = None
    style: str | None = None


class Lists(Strict):
    version: Literal[1] = 1
    default: list[str] = Field(default_factory=list)
    groups: dict[str, Group] = Field(default_factory=dict)
    names: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_groups(self):
        ids = set()
        members = set(self.default)
        if len(members) != len(self.default):
            raise ValueError("默认清单重复")
        for name, g in self.groups.items():
            label(name)
            if g.style is not None:
                label(g.style)
            if (
                g.identity in ids
                or len(set(g.members)) != len(g.members)
                or (g.benchmark is not None and g.benchmark not in g.members)
            ):
                raise ValueError("分组身份、成员或基准无效")
            ids.add(g.identity)
            members.update(g.members)
        if set(self.names) != members or any(
            daily_instrument(s, index_only=True).canonical_symbol != s for s in members
        ):
            raise ValueError("清单代码无效")
        return self


class Selection(Strict):
    identity: str
    title: str
    inputs: list[str]
    origins: dict[str, list[str]]
    errors: dict[str, str]
    groups: dict[str, Group]

    @property
    def expanded(self) -> int:
        return sum(map(len, self.origins.values()))


def location(config: Path | None) -> Path:
    return (daily_config_path(config) or Path("config.yaml")).with_name("watchlists.local.yaml")


def read(config: Path | None) -> Lists:
    path = location(config)
    if not path.exists():
        return Lists()
    try:
        return Lists.model_validate(yaml.safe_load(path.read_text()))
    except (OSError, ValueError, yaml.YAMLError, InputError) as exc:
        raise InputError(f"无法读取自选文件 {path}，请核对格式") from exc


def expand(tokens: list[str], book: Lists, settings: Settings) -> Selection:
    if any(not token.isprintable() for token in tokens):
        raise InputError("清单输入含控制字符")
    origins = {}
    errors = {}
    groups = {}
    for token in tokens or book.default:
        try:
            if token.startswith("@"):
                name = token[1:]
                if name not in book.groups:
                    raise InputError(f"未知分组 {name!r}")
                groups[name] = book.groups[name]
                members = groups[name].members
            else:
                members = [
                    daily_instrument(token, index_only=True, settings=settings).canonical_symbol
                ]
        except InputError as exc:
            errors[token] = str(exc)
            members = [token]
        for s in members:
            origins.setdefault(s, []).append(token)
    if not tokens:
        identity, title = "default", "默认自选"
    elif len(tokens) == 1 and groups:
        title = next(iter(groups))
        identity = groups[title].identity
    else:
        identity = "temp-" + digest([sorted(origins), sorted(g.identity for g in groups.values())])
        title = "临时组合"
    return Selection(
        identity=identity,
        title=title,
        inputs=tokens or book.default,
        origins=origins,
        errors=errors,
        groups=groups,
    )


def describe(book: Lists, config: Path | None, name: str | None = None) -> str:
    def display(items):
        return "、".join(f"{book.names[s]} ({s})" for s in items) or "空"

    lines = [str(location(config).absolute())]
    if name and name not in book.groups:
        raise InputError("未知分组")
    if not name:
        default = load_settings(daily_config_path(config)).default_index
        lines.append(
            "默认运行 · " + (display(book.default) if book.default else default or "显示帮助")
        )
    for key, g in book.groups.items():
        if not name or key == name:
            lines.append(
                f"@{key} · {display(g.members)} · 基准 {g.benchmark or '未设'} · 风格 {g.style or '未设'}"
            )
    return "\n".join(lines)


def edit(
    config: Path | None,
    op: str,
    tokens: list[str],
    *,
    name: str | None = None,
    benchmark: str | None = None,
    style: str | None = None,
) -> str:
    path = location(config)
    if name is not None:
        label(name)
    if style is not None:
        label(style)
    if not tokens and not name:
        raise InputError("请指定指数")
    settings = load_settings(daily_config_path(config))
    try:
        with path.with_suffix(".yaml.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            book = read(config)
            selection = expand(tokens, Lists(), settings) if tokens else None
            if selection and selection.errors:
                raise InputError("\n".join(f"{s} · {e}" for s, e in selection.errors.items()))
            members = list(selection.origins) if selection else []
            notice = ""
            if name:
                old = book.groups.get(name)
                before = old.members if old else []
                if op == "delete":
                    if not old or tokens or benchmark or style:
                        raise InputError("只能单独删除已有组")
                    del book.groups[name]
                    after = []
                else:
                    after = members or before
                    if not after:
                        raise InputError("新组需要成员")
                    base = old.benchmark if old else None
                    if benchmark is not None:
                        base = daily_instrument(
                            benchmark, index_only=True, settings=settings
                        ).canonical_symbol
                        if base not in after:
                            raise InputError("基准须为组内指数")
                    elif base and base not in after:
                        notice = "原基准已移除，比较设置失效\n"
                        base = None
                    book.groups[name] = Group(
                        identity=old.identity if old else uuid4().hex,
                        members=after,
                        benchmark=base,
                        style=style or (old.style if old else None),
                    )
            else:
                before = book.default
                after = (
                    list(dict.fromkeys(before + members))
                    if op == "add"
                    else [s for s in before if s not in members]
                )
                book.default = after
            book.names = {
                s: INDEX_NAMES.get(s, s)
                for seq in [book.default, *[g.members for g in book.groups.values()]]
                for s in seq
            }
            data = book.model_dump()
            Lists.model_validate(data)
            if path.exists() and not path.stat().st_mode & 0o222:
                raise InputError("自选文件只读")
            atomic_write(path, yaml.safe_dump(data, allow_unicode=True, sort_keys=False))
            return (
                notice
                + "新增 "
                + ("、".join(s for s in after if s not in before) or "无")
                + " · 移除 "
                + ("、".join(s for s in before if s not in after) or "无")
                + "\n"
                + describe(book, config)
            )
    except OSError as exc:
        raise InputError(f"无法保存自选文件 {path}") from exc
