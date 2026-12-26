"""An opt-in local budget preset. No holdings, account reference or execution tokens."""

from pathlib import Path
from threading import RLock

from rotation_market import atomic_json, read_json
from rotation_plan import (
    AccountError,
    allocate,
    budget_amount,
    choose,
    reference_prices,
    usd,
)


class MonthlyReference:
    def __init__(self, root):
        self.folder = Path(root) / "reference"
        self.config = self.folder / "preset.json"
        self.lock = RLock()

    def update(self, selection, now, fields=None):
        with self.lock:
            try:
                if fields is not None:
                    if fields == {"clear": True}:
                        self.config.unlink(missing_ok=True)
                        return {"saved": False}
                    if (
                        set(fields) != {"budget", "rule", "selection"}
                        or fields["selection"] != selection["id"]
                    ):
                        raise AccountError("请按当前名单重新设置月度预算。")
                    budget = budget_amount(fields["budget"])
                    group = choose(selection, fields["rule"])
                    fields = {"budget": usd(budget), "rule": group["id"]}
                    atomic_json(self.config, fields)
                else:
                    try:
                        fields = read_json(self.config)
                    except FileNotFoundError:
                        return {"saved": False}
                    if not isinstance(fields, dict) or set(fields) != {"rule", "budget"}:
                        raise AccountError("预算设置异常，请重新保存。")
                    group = choose(selection, fields["rule"])
                    budget = budget_amount(fields["budget"])
                prices = reference_prices(group)
                result = allocate(group, budget, {}, [], prices)
                # Recompute from the pinned ranking. No account-derived document is accepted as a plan.
                reference = {
                    **result,
                    "status": "ok",
                    "month": selection["month"],
                    "selection": selection["id"],
                    "rule": group["id"],
                    "signal": selection["signal"],
                    "first": selection["first"],
                    "label": group["label"],
                    "mode": "research",
                    "live": False,
                    "note": "按已保存预算和上月末价格自动试算。未读取持仓，不能转为委托。",
                }
                path = self.folder / (selection["month"] + ".json")
                try:
                    cached = read_json(path)
                except (FileNotFoundError, ValueError):
                    cached = {}
                if (
                    isinstance(cached, dict)
                    and cached.get("reference") == reference
                    and isinstance(cached.get("created"), str)
                ):
                    created = cached["created"]
                else:
                    created = now.isoformat()
                    atomic_json(path, {"created": created, "reference": reference})
                return {"saved": True, "reference": {**reference, "generated": created}}
            except (OSError, ValueError, TypeError) as exc:
                raise AccountError("本机预算设置不可读写，请重新保存或清除设置。") from exc
