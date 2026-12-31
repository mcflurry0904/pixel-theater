"""Stage transitions and isolated role inputs. No conversation state in providers."""

from pathlib import Path

from protocol import simulator

from . import assets, directing, grill
from .workspace import Workspace


class Pipeline:
    def __init__(self, root, provider, max_heal_rounds=3):
        if max_heal_rounds < 0:
            raise ValueError("自愈轮数不能为负")
        self.ws = Workspace(root, provider.name)
        self.provider = provider
        self.limit = max_heal_rounds

    @property
    def state(self):
        return self.ws.state

    def init(self, source, manifests):
        ws = self.ws
        outputs = ("rounds", "packs", "mounts.json", "script.md", "draft.json", "casting.json",
                   "script-notes.md", "fix-tickets.md", "handoff-desk.json", "timeline.json",
                   "storyboard-readout.md", "asset-requests.md", "state.json")
        if any((ws.root / name).exists() for name in outputs):
            raise ValueError("工作目录已有制片文件，请续跑或另选目录")
        target = ws.root / "source.md"
        if target.exists() and target.resolve() != Path(source).resolve():
            raise ValueError("拒绝覆盖已有片源")
        text = Path(source).read_text(encoding="utf-8-sig")
        if not text.strip():
            raise ValueError("片源不能为空")
        mounts = assets.mounts(ws.root, manifests, [])
        if not target.exists():
            ws.put("source.md", text)
        ws.put("mounts.json", mounts)
        ws.save("READY", script=0, cast=0, draft=0, validation=None)

    def _script(self):
        return self.ws.checked("script.md", self.state["script"])

    def write(self, notes=None):
        ws = self.ws
        ws.require("SCRIPT_REVIEW" if notes else "READY")
        context = {"source.md": grill.blind(ws.text("source.md"), source=True)}
        if notes:
            context.update({"script.md": grill.blind(self._script()),
                            "script-notes.md": grill.blind(notes)})
        self._record_script(self.provider.ask("writer", context))

    def sync_manual(self, approve=False):
        """Register a manual edit before casting. Never reuse votes on the previous text."""
        self.ws.require("SCRIPT_REVIEW")
        self._record_script(self.ws.text("script.md"), manual=True)
        if approve:
            self.decide(grill.Decision(approve=True))

    def _record_script(self, text, manual=False):
        ws = self.ws
        script = grill.check_script(text)
        number = self.state["script"] + 1
        ws.snapshot("script.md", number, script)
        (ws.root / "script-notes.md").unlink(missing_ok=True)
        ws.save("SCRIPT_REVIEW", script=number, reviewed=False, manual_script=manual)

    def cast(self, manifests=(), notes="", overrides=None):
        ws = self.ws
        ws.require("SCRIPT_LOCKED", "WAITING_ASSETS", "CAST_REVIEW")
        mounts = assets.mounts(ws.root, manifests, ws.load("mounts.json"))
        inventory = assets.inventory(ws.root, mounts)
        script = self._script()
        if overrides:
            cast = ws.checked("casting.json", self.state["cast"])
            old_mapping = dict(cast["mapping"])
            kinds = {f"{pack}:{key}": asset["kind"] for pack, data in inventory.items()
                     for key, asset in data["assets"].items()}
            for name, ref in overrides.items():
                old = old_mapping.get(name)
                if old is None:
                    raise ValueError(f"未知映射 {name}")
                if ref not in kinds or kinds.get(old) != kinds[ref]:
                    raise ValueError(f"覆写 {name} 需要已挂载的同类资产")
                cast["mapping"][name] = ref
            active_refs = set(cast["mapping"].values())
            for pose_name, pose in cast["states"].items():
                old = pose["asset"]
                owners = [n for n, a in old_mapping.items() if a == old]
                changed = [n for n in owners if n in overrides]
                if not changed:
                    continue
                matched = [n for n in owners if pose_name == n or pose_name.startswith(n)]
                if matched:
                    owner = max(matched, key=len)
                    if owner in overrides:
                        pose["asset"] = overrides[owner]
                elif old not in active_refs:
                    unique_refs = {overrides[n] for n in changed}
                    if len(unique_refs) == 1:
                        pose["asset"] = next(iter(unique_refs))
                    else:
                        raise ValueError(f"状态 {pose_name} 无法确定归属，请按角色前缀区分或重选")
        else:
            context = {"script.md": script, "inventory": inventory}
            if notes:
                context["human_notes"] = notes
                context["casting.json"] = ws.checked("casting.json", self.state["cast"])
            cast = self.provider.ask("casting", context)
        assets.check_cast(cast, inventory)
        number = self.state["cast"] + 1
        if cast["missing"]:
            title = script.splitlines()[0].lstrip("# ")
            sheet = assets.requests_markdown(cast["missing"], title, inventory)
            ws.snapshot("asset-requests.md", number, sheet)
        else:
            (ws.root / "asset-requests.md").unlink(missing_ok=True)
        ws.snapshot("mounts.json", number, mounts)
        ws.snapshot("casting.json", number, cast)
        ws.put(f"rounds/cast_notes_r{number}.json", dict(notes=notes, overrides=overrides))
        ws.save("WAITING_ASSETS" if cast["missing"] else "CAST_REVIEW", cast=number)

    def _production(self):
        mounts = self.ws.checked("mounts.json", self.state["cast"])
        inventory = assets.inventory(self.ws.root, mounts)
        cast = self.ws.checked("casting.json", self.state["cast"])
        assets.check_cast(cast, inventory)
        if cast["missing"]:
            raise ValueError("仍有 P0 视觉缺口")
        return {"script.md": self._script(), "inventory": inventory,
                "casting.json": cast, "asset_packs": mounts}

    def approve_cast(self):
        self.ws.require("CAST_REVIEW")
        self._production()
        self.ws.save("CAST_LOCKED")

    def direct(self, review=None):
        self.ws.require("DRAFT_REVIEW" if review is not None else "CAST_LOCKED")
        directing.rehearse(self.ws, self.provider, self._production(), self.limit, review)

    def review(self, draft=False):
        ws = self.ws
        ws.require("DRAFT_REVIEW" if draft else "SCRIPT_REVIEW")
        number = self.state["draft" if draft else "script"]
        name = "tickets" if draft else "script-notes"
        history = f"rounds/{name}_r{number}"
        script = self._script()
        if self.state["reviewed"]:
            return grill.validate_review(ws.load(history + ".json"),
                                         ws.checked("draft.json", number) if draft else None)
        if draft:
            context = {"script.md": script, "draft.json": ws.checked("draft.json", number),
                       "storyboard-readout.md": ws.checked("storyboard-readout.md", number)}
            result = self.provider.ask("critic", context)
            grill.validate_review(result, context["draft.json"])
        else:
            context = {"source.md": grill.blind(ws.text("source.md"), source=True),
                       "script.md": grill.blind(script)}
            result = grill.validate_review(self.provider.ask("script_critic", context))
        markdown = grill.render(result, draft)
        ws.put(history + ".json", result)
        ws.put(history + ".md", markdown)
        ws.put("fix-tickets.md" if draft else "script-notes.md", markdown)
        ws.save(self.state["phase"], reviewed=True)
        return result

    def decide(self, decision, draft=False):
        ws = self.ws
        ws.require("DRAFT_REVIEW" if draft else "SCRIPT_REVIEW")
        decision.check_intent()
        kind = "draft" if draft else "script"
        number = self.state[kind]
        if not draft and decision.approve and self.state.get("manual_script") and not self.state["reviewed"]:
            self._script()
            review = dict(summary="制片人直接批准手改稿，未进行 AI 审查。", items=[])
        else:
            review = self.review(draft)
        selected = decision.select(review, ws.checked("draft.json", number) if draft else None)
        notes = grill.render(selected, draft, "" if draft else decision.notes)
        if decision.approve and any(t["priority"] == "P0" for t in selected["items"]):
            notes += "\n制片人明确放行，以上 P0 已豁免。\n"
        if decision.approve:
            if draft:
                self.handoff(selected, decision=decision, notes=notes)
            else:
                self._script()
                ws.put(f"rounds/{kind}_decision_r{number}.json",
                       dict(decision=vars(decision), effective=selected))
                ws.put(f"rounds/{kind}_effective_r{number}.md", notes)
                ws.put("script-notes.md", notes)
                ws.save("SCRIPT_LOCKED")
        else:
            if draft:
                self.direct(selected)
            else:
                self.write(notes)
            ws.put(f"rounds/{kind}_decision_r{number}.json",
                   dict(decision=vars(decision), effective=selected))
            ws.put(f"rounds/{kind}_effective_r{number}.md", notes)
            if draft:
                ws.put("fix-tickets.md", notes)
            self.review(draft)

    def handoff(self, selected, decision=None, notes=None):
        ws = self.ws
        ws.require("DRAFT_REVIEW")
        production = self._production()
        number = self.state["draft"]
        draft = ws.checked("draft.json", number)
        ws.checked("storyboard-readout.md", number)
        report = directing.validate(draft, production["asset_packs"], production["casting.json"], ws.root)
        if not report["ok"]:
            raise ValueError("当前候选卡带已失效，禁止移交")
        if simulator.compile(draft, base_dir=ws.root) != ws.checked("timeline.json", number):
            raise ValueError("清单或编译结果已变化，禁止移交旧场记")
        if decision is not None and notes is not None:
            ws.put(f"rounds/draft_decision_r{number}.json",
                   dict(decision=vars(decision), effective=selected))
            ws.put(f"rounds/draft_effective_r{number}.md", notes)
            ws.put("fix-tickets.md", notes)
        # An explicit producer override is auditable and never looks like a clean pass.
        waived = [item for item in selected["items"] if item["priority"] == "P0"]
        notes_list = [item for item in selected["items"] if item["priority"] == "P1"]
        ws.put("handoff-desk.json", dict(
            draft="draft.json", script="script.md", timeline="timeline.json",
            storyboard="storyboard-readout.md", tickets="fix-tickets.md",
            asset_packs=production["asset_packs"], fallbacks=production["casting.json"]["fallbacks"],
            summary=selected["summary"], notes=notes_list, waived_p0=waived, revision=number))
        ws.save("DONE", validation=report)

    def run(self, auto=False, manifests=()):
        """Pause on each fresh review. Automatic retries are bounded per invocation."""
        for _ in range(32):
            phase = self.state["phase"]
            if phase == "READY":
                self.write()
            elif phase == "SCRIPT_LOCKED" or (phase == "WAITING_ASSETS" and manifests):
                self.cast(manifests)
                manifests = ()
            elif phase == "CAST_REVIEW":
                if not auto:
                    return
                self.approve_cast()
            elif phase == "CAST_LOCKED":
                self.direct()
            elif phase in ("SCRIPT_REVIEW", "DRAFT_REVIEW"):
                draft = phase == "DRAFT_REVIEW"
                self.review(draft)
                if not auto:
                    return
                self.decide(grill.Decision(auto=True), draft)
            else:
                return
        raise ValueError("自动推进达到 32 步，已保留断点，请检查未解决的意见")
