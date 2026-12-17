# SPDX-License-Identifier: GPL-3.0-or-later
"""只读探测：中控屏（``xiaomi.controller.oh4w``）的多键结构。

背景：这台设备的规格里有 3 个 ``switch`` 服务（siid 14 / 15 / 16，分别叫
Left / Middle / Right Switch Service），每路各有 ``on`` 与 ``mode``
（0 = Wired And Wireless，1 = Wireless）。它的品类是 ``control-panel``，
2026-12-17 起 ``catalog.profile_for`` 对带 ``switch`` 服务的 control-panel
走多键档案（``CONTROL_PANEL``，layout=switch），卡片 / 详情页按三路按键展示；
本脚本用来只读复核真机上的服务结构、当前值与 ``build_card`` 结果。

本脚本只做只读探测，不发任何写请求、不跑动作：
  * 列出拓扑里该房间的中控屏及虚拟子设备（``did.sN``，N 就是 siid）；
  * 打印规格里的 ``switch`` 服务与 ``on`` / ``mode`` 属性；
  * 可选读一次当前值（``--read``，走 ``Client.read`` → 云端 ``prop/get``）；
  * 打印当前 ``build_card`` 的结果，对照"三路是否都收进了 gangs"。

用法（项目根目录，房间名用占位示例）：

    .venv/Scripts/python.exe -X utf8 scripts/probe_control_panel.py --room 示例家庭-示例房间
    .venv/Scripts/python.exe -X utf8 scripts/probe_control_panel.py --room 共享家庭-示例房间 --read
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mihome.core.api import Client, PropRef  # noqa: E402
from mihome.core.catalog import build_card, profile_for  # noqa: E402
from mihome.core.spec import SpecRepository  # noqa: E402

TARGET_MODEL = "xiaomi.controller.oh4w"


def _find_nodes(topo, room_arg: str):
    """按「家庭-房间」或纯房间名找设备；家庭名用 display_name（共享家庭也能对上）。"""
    home_filter, room_filter = "", room_arg
    # 节点的 node.home 是云端原始名（共享家庭常常就是数字 id），显示名走 display_name
    alias = {h.display_name: h.name for h in topo.homes}
    alias.update({h.name: h.name for h in topo.homes})
    if "-" in room_arg:
        head, tail = room_arg.rsplit("-", 1)
        if head in alias:
            home_filter, room_filter = alias[head], tail
    out = []
    for node in topo.real_devices():
        if node.model != TARGET_MODEL:
            continue
        if room_filter not in (node.room or ""):
            continue
        if home_filter and (node.home or "") != home_filter:
            continue
        out.append(node)
    return out, home_filter, room_filter


def _print_card(spec, node) -> None:
    card = build_card(
        spec, did=node.did, model=node.model,
        gang_names=node.gang_names, gang_rooms=node.gang_rooms,
    )
    prof = profile_for(spec.category, spec)
    print(f"  当前档案：profile_for({spec.category!r}) → {prof.category} (layout={prof.layout})")
    print(f"  controls（{len(card.controls)}）：")
    for c in card.controls:
        p = c.prop
        if p is None:
            print(f"    {c.slot:<12} {c.label} —— 未绑定")
        else:
            print(f"    {c.slot:<12} {c.label:<6} {c.role:<8} {p.method} {p.name}")
    print(f"  gangs（{len(card.gangs)}）：")
    for g in card.gangs:
        print(f"    siid={g.siid} label={g.label} power={g.power.method} "
              f"mode={g.mode.method if g.mode else None} wireless={g.wireless_value}")
    if not card.gangs:
        print("    （空 —— 因为 layout 不是 switch，_gangs 没被调用）")
    if card.metrics:
        print("  metrics：" + "、".join(
            f"{m.slot}={m.prop.name if m.prop else '—'}" for m in card.metrics))


def main() -> int:
    ap = argparse.ArgumentParser(description="只读探测中控屏的多键结构")
    ap.add_argument("--room", required=True, help="家庭-房间（或纯房间名）")
    ap.add_argument("--read", action="store_true", help="额外读一次各路的 on/mode/fault（只读）")
    args = ap.parse_args()

    client = Client()
    if not client.available:
        print("未登录或凭据不可用。")
        return 1
    topo = client.load_topology()
    nodes, home_filter, room_filter = _find_nodes(topo, args.room)
    if not nodes:
        print(f"在「{args.room}」没找到 {TARGET_MODEL} 设备。")
        print("拓扑里同型号设备所在房间：")
        for n in topo.real_devices():
            if n.model == TARGET_MODEL:
                print(f"  {n.home}/{n.room}")
        return 1

    repo = SpecRepository()
    specs = repo.get_many([n.spec_type for n in nodes])
    for node in nodes:
        spec = specs.get(node.spec_type)
        print(f"\n=== {node.name}  model={node.model}  online={node.online}")
        print(f"  位置：{node.home} / {node.room}")
        print(f"  did={node.did}  spec_type={node.spec_type}")
        print("  虚拟子设备（did.sN → siid）：")
        for c in node.children:
            print(f"    s{c.siid}  name={c.name!r}  room={c.room!r}")
        if spec is None:
            print("  取不到规格")
            continue
        print(f"  规格：{spec.urn}")
        print("  switch 服务：")
        refs: list[tuple[str, PropRef]] = []
        for svc in spec.services:
            if svc.name != "switch":
                continue
            print(f"    siid={svc.siid}  {svc.description}")
            for p in svc.properties:
                vl = ""
                if p.value_list:
                    vl = "  值：" + " / ".join(f"{o.value}={o.label}" for o in p.value_list)
                print(f"      piid={p.piid} {p.name:<6} fmt={p.format} access={p.access}{vl}")
                if p.name in ("on", "mode", "fault"):
                    refs.append((f"{svc.siid}.{p.piid} {p.name}", PropRef(node.did, svc.siid, p.piid)))
        _print_card(spec, node)
        if args.read:
            print("  当前值（只读）：")
            got = client.read([r for _, r in refs])
            for label, ref in refs:
                rv = got.get(ref)
                if rv is None:
                    print(f"    {label:<14} —— 没有响应")
                else:
                    print(f"    {label:<14} = {rv.value!r}  code={rv.code} ok={rv.ok}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
