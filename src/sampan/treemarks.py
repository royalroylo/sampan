"""Forgetting what a tree action left on a session that is no longer in that state.

`stopping` (a stop in progress) and `stopped_by` (an agent stopped it) are only true until something else happens to the
session: a person stops it, moves it, or it is started again. The check that matters is made when the record is used
(tree.stop_record_valid compares the conversation id and the conversation file), so this clearing is a tidy-up and is
best-effort: it never raises, never fails a stop or a restore, and writes a line to the action log when it could not.
It acts only when tree-runtime.json exists (no file is created), whatever [tree] enabled says.
"""
from . import actionlog, clock, tree
from .registry import RegistryError, load_rows


def clear(cfg, *, rows=(), names=()):
    """Clear the marks of these registry Rows and of the sessions with these tmux names."""
    try:
        if not tree.runtime_exists(cfg.state_dir):
            return
        ids = [r.id for r in rows if getattr(r, "id", "")]
        if names:
            by_name = {r.tmux: r for r in load_rows(cfg.registry_path, codex_profile=cfg.codex.profile)}
            ids += [by_name[n].id for n in names if n in by_name and by_name[n].id]
        now = clock.now_dt()
        for id_ in dict.fromkeys(ids):
            why = tree.clear_target(cfg.state_dir, id_, now=now)
            if why:
                actionlog.append(cfg, "tree", [f"清掉 {id_[:8]} 的停止記錄失敗（不影響這次操作）：{why}"])
    except (RegistryError, OSError, tree.TreeError) as e:
        try:
            actionlog.append(cfg, "tree", [f"清掉停止記錄失敗（不影響這次操作）：{e}"])
        except Exception:  # noqa: BLE001  a tidy-up never breaks what it rides on
            pass
    except Exception:  # noqa: BLE001
        pass
