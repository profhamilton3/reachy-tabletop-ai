"""Build a perceived_scene.v1 document (and its part_scene.v1 annex) from a Part presentation capture. Offline: reads
files, writes two JSON files, moves nothing and sends nothing.

    python scripts/part_scene.py part.zip --reference empty-board.zip --head-sweep head-sweep.zip \\
        --captured-utc 2026-11-28T12:00:00Z --out out/part1

Inputs are viewer capture bundles (.zip): the Part presentation run, the session's empty-board reference run (the same
procedure, recorded as the empty board) and a Head sweep run, taken under the same rig. A bundle does not record the
measured scene, the mount or the rig epoch, so they are options; --rig-epoch is the epoch the head sweep AND the part
run were captured under (a sweep from before the rig moved is refused). Writes <prefix>.perceived_scene.json and
<prefix>.part_scene.json (the annex: hole, orientation, colour and the size bounds, which the scene has no field for).
See docs/PART_PERCEPTION.md ("Into a perceived scene").

Exit status: 0 both files were written; 2 the inputs were refused (a part scene cannot be made from them).
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from reachy_ai.perception import part_perception as pp  # noqa: E402
from reachy_ai.perception import part_scene_adapter as adapter  # noqa: E402
from reachy_ai.perception import scene_builder as builder  # noqa: E402
from reachy_ai.perception import scene_contract as contract  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("part", help="Part presentation capture bundle (.zip)")
    parser.add_argument("--reference", required=True, help="the empty-board reference run's bundle (.zip)")
    parser.add_argument("--head-sweep", required=True, help="Head sweep capture bundle (.zip), for the board pose")
    parser.add_argument("--rig-layout-id", default=adapter.DEFAULT_RIG_LAYOUT_ID,
                        help="the measured scene the rig is modelled by (default: %(default)s)")
    parser.add_argument("--mount-id", default=builder.DEFAULT_MOUNT_ID)
    parser.add_argument("--rig-epoch", type=int, default=0,
                        help="the epoch the head sweep and the part run were captured under (default 0)")
    parser.add_argument("--scene-name", help="sim: the scene file's name, recorded in the rig")
    parser.add_argument("--captured-utc",
                        help="when the part's pair was received, e.g. 2026-11-28T12:00:00Z; used only when the "
                             "bundle does not record it")
    parser.add_argument("--out", help="output prefix (default: the part bundle's name without .zip, here)")
    parser.add_argument("--out-dir", help="directory for the two files (default: where --out points)")
    args = parser.parse_args(argv)
    part_path = Path(args.part)
    prefix = Path(args.out) if args.out else Path(part_path.stem)
    if args.out_dir:
        prefix = Path(args.out_dir) / prefix.name
    try:
        part_data = part_path.read_bytes()
        reference_path = Path(args.reference)
        reference = pp.load_run(reference_path.read_bytes(), reference_path.name)
        sweep_data = Path(args.head_sweep).read_bytes()
        rig = adapter.sweep_rig(sweep_data, rig_layout_id=args.rig_layout_id, mount_id=args.mount_id,
                                rig_epoch=args.rig_epoch, scene_name=args.scene_name)
        sweep = builder.head_sweep_fit(args.head_sweep)
        part_scene = adapter.build_part_scene(part_data, reference, sweep, rig, rig_epoch=args.rig_epoch,
                                              captured_utc=args.captured_utc)
        scene_text, annex_text = contract.dumps(part_scene.scene), part_scene.dumps_annex()
    except (adapter.PartSceneRefused, pp.PartRefused, builder.SceneRefused, contract.SceneContractError) as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return 2
    except OSError as exc:
        print("cannot read %s" % exc, file=sys.stderr)
        return 2
    scene_file = prefix.with_name(prefix.name + ".perceived_scene.json")
    annex_file = prefix.with_name(prefix.name + ".part_scene.json")
    try:
        scene_file.parent.mkdir(parents=True, exist_ok=True)
        scene_file.write_text(scene_text)
        annex_file.write_text(annex_text)
    except OSError as exc:
        print("cannot write %s" % exc, file=sys.stderr)
        return 2
    print("wrote %s and %s: scene %s, %d object(s), %d off board, %d warning(s)" % (
        scene_file, annex_file, part_scene.scene.scene_id, len(part_scene.scene.objects),
        len(part_scene.scene.off_board), len(part_scene.scene.warnings)), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
