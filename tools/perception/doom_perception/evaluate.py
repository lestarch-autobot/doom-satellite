"""Score the perception network against engine truth on frames it was not trained on."""

import argparse
import pathlib

import numpy as np
import torch

from .env import WALL_KINDS, WEIGHTS, palette
from .labels import CLASSES
from .net import Perceiver, decode


def score(frames, see, threshold=0.4, near=800.0, batch=32):
    enemy = np.zeros(3, int)  # found, missed, false
    items = np.zeros(3, int)
    clean_false = clean = 0
    z_err, walls, blocks, right_type, turned = [], [], [], [], []
    kinds = np.zeros((len(WALL_KINDS), 3), int)
    either = np.zeros(3, int)  # switch or exit switch: one art can be either, and the pilot goes to both alike
    edges, edge_err = np.zeros(3, int), []  # found, missed, false
    for i in range(0, len(frames), batch):
        chunk = frames[i : i + batch]
        x = see.pal[torch.from_numpy(np.array(chunk["pixels"])).long().to(see.device)].permute(0, 3, 1, 2)
        with torch.inference_mode():
            obj, col, compass, _, drop = see.net(x)
        if "drop" in chunk.dtype.names and see.drops:
            there, logz = drop.cpu().numpy().transpose(1, 0, 2)
            t, p = (chunk["drop"] > 0) & (chunk["drop"] < near), there > 0
            edges += (t & p).sum(), (t & ~p).sum(), (~t & p & (chunk["drop"] <= 0)).sum()
            edge_err.append(np.abs(np.exp(logz[t & p] + 5.5) / chunk["drop"][t & p] - 1))
        facts = decode(obj, col, threshold)
        read = np.arctan2(*compass[:, :2].cpu().numpy().T[::-1]) / 4
        turned.append(np.abs((read - chunk["pose"][:, 2] + np.pi / 4) % (np.pi / 2) - np.pi / 4))
        for r, f in zip(chunk, facts):
            true = r["objects"][r["objects"]["cls"] >= 0]
            for tally, group in ((enemy, range(5)), (items, range(5, len(CLASSES)))):
                want = [o for o in true if o["cls"] in group and not o["faint"] and o["depth"] < near]
                spare = [o for o in true if o["cls"] in group and (o["faint"] or o["depth"] >= near)]
                got = sorted((o for o in f["objects"] if o["cls"] in group), key=lambda o: -o["score"])
                false = 0
                for o in got:
                    def close(t):
                        return abs(t["cx"] - o["x"]) < max(6, t["w"] * 0.5) and abs(np.log(t["depth"] / o["depth"])) < 0.5  # noqa: B023
                    hit = next((t for t in want if close(t)), None)
                    if hit is not None:
                        want = [t for t in want if t is not hit]
                        tally[0] += 1
                        if tally is enemy:
                            z_err.append(abs(o["depth"] / hit["depth"] - 1))
                            right_type.append(o["cls"] == hit["cls"])
                    elif not any(close(t) for t in spare) and o["depth"] < near:
                        false += 1
                tally[1] += len(want)
                tally[2] += false
                if tally is enemy:
                    clean += 1
                    clean_false += false > 0
            for name, out in (("wall", walls), ("block", blocks)):
                ok = r[name] > 0
                out.append(np.abs(f[name][ok] / r[name][ok] - 1))
            for k in range(len(WALL_KINDS)):
                t, p = r["block_kind"] == k, f["block_kind"] == k
                kinds[k] += (t & p).sum(), (t & ~p).sum(), (~t & p).sum()
            t, p = np.isin(r["block_kind"], (3, 4)), np.isin(f["block_kind"], (3, 4))
            either += (t & p).sum(), (t & ~p).sum(), (~t & p).sum()
    walls, blocks, turned = np.concatenate(walls), np.concatenate(blocks), np.degrees(np.concatenate(turned))
    return {
        "frames": len(frames),
        "compass error in degrees, median": float(np.median(turned)), "compass error, p90": float(np.percentile(turned, 90)),
        "enemies found": enemy[0] / max(enemy[:2].sum(), 1), "enemies in view": int(enemy[:2].sum()),
        "frames with a false enemy": clean_false / max(clean, 1), "enemy type right": float(np.mean(right_type)),
        "enemy distance error, median": float(np.median(z_err)),
        "items found": items[0] / max(items[:2].sum(), 1), "false items per frame": items[2] / len(frames),
        "eye-level distance error, median": float(np.median(walls)), "p90": float(np.percentile(walls, 90)),
        "obstacle distance error, median": float(np.median(blocks)), "p90 ": float(np.percentile(blocks, 90)),
        **({"drop columns found / correct": (round(edges[0] / max(edges[:2].sum(), 1), 3), round(edges[0] / max(edges[0] + edges[2], 1), 3)),
            "drop distance error, median": float(np.median(np.concatenate(edge_err)))} if edge_err else {}),
        **{f"{WALL_KINDS[k]} columns found / correct": (round(kinds[k][0] / max(kinds[k][:2].sum(), 1), 3), round(kinds[k][0] / max(kinds[k][0] + kinds[k][2], 1), 3)) for k in range(1, 6)},
        "switch of either kind columns found / correct": (round(either[0] / max(either[:2].sum(), 1), 3), round(either[0] / max(either[0] + either[2], 1), 3)),
    }  # fmt: skip


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data", type=pathlib.Path, required=True)
    p.add_argument("--wad", required=True)
    p.add_argument("--weights", default=WEIGHTS)
    p.add_argument("--frames", type=int, default=3000)
    p.add_argument("--threshold", type=float, nargs="+", default=[0.4])
    a = p.parse_args()
    files = sorted(a.data.glob("*.npy"))
    frames = np.concatenate([np.load(f, mmap_mode="r")[: max(a.frames // len(files), 1)] for f in files])
    frames = frames[frames["map"] > 0]  # an unfinished shard ends in blank records
    print("maps", *np.unique(frames["map"]), "in", a.data)
    see = Perceiver(a.weights, palette(a.wad))
    for t in a.threshold:
        print(f"threshold {t}")
        for k, v in score(frames, see, t).items():
            print(f"  {k}: {v:.4f}" if isinstance(v, float) else f"  {k}: {v}")


if __name__ == "__main__":
    main()
