"""Train the perception network on engine-labelled frames."""

import argparse
import pathlib
import shutil
import time

import numpy as np
import torch
from torch.nn import functional as F

from .env import palette
from .labels import CLASSES, ENEMIES
from .net import GRID_H, GRID_W, KINDS, STRIDE, Perception


FAR = 300.0  # units beyond which an enemy is small on screen


def targets(objects, far_weight=1.0):
    """Heat map, regression targets and an ignore mask for objects that are barely showing."""
    b = len(objects)
    heat = np.zeros((b, len(CLASSES), GRID_H, GRID_W), np.float32)
    weight = np.ones_like(heat)
    reg, on = np.zeros((b, 3, GRID_H, GRID_W), np.float32), np.zeros((b, GRID_H, GRID_W), np.float32)
    yy, xx = np.mgrid[:GRID_H, :GRID_W]
    for i, row in enumerate(objects):
        for o in row[row["cls"] >= 0][::-1]:  # far to near, so near objects own shared cells
            gx, gy = min(int(o["cx"] / STRIDE), GRID_W - 1), min(int(o["cy"] / STRIDE), GRID_H - 1)
            sx, sy = max(0.7, o["w"] / STRIDE / 6), max(0.7, o["h"] / STRIDE / 6)
            g = np.exp(-((xx - gx) ** 2) / (2 * sx**2) - (yy - gy) ** 2 / (2 * sy**2))
            if o["faint"]:
                weight[i, :, g > 0.3] = 0
                continue
            heat[i, o["cls"]] = np.maximum(heat[i, o["cls"]], g)
            near = g > 0.6
            weight[i, o["cls"], gy, gx] = far_weight if o["cls"] < len(ENEMIES) and o["depth"] > FAR else 1
            on[i][near] = 1
            reg[i, 0][near] = np.log(o["depth"]) - 5.5
            reg[i, 1][near] = o["cx"] / STRIDE - (xx[near] + 0.5)
            reg[i, 2][near] = (np.log(o["w"]) - 3) / 2
    return heat, weight, reg, on


def losses(obj, col, compass, slime, heat, weight, reg, on, wall, block, wall_kind, block_kind, real_look, real_things, angle, slime_area):
    n = len(CLASSES)
    p = obj[:, :n].sigmoid().clamp(1e-4, 1 - 1e-4)
    pos = (heat > 0.999).float()
    focal = pos * (1 - p) ** 2 * p.log() + (1 - pos) * (1 - heat) ** 4 * p**2 * (1 - p).log()
    weight = weight * real_things[:, None, None, None]
    on = on * real_things[:, None, None]
    pos = pos * real_things[:, None, None, None]
    det = -(focal * weight).sum() / pos.sum().clamp(min=1)
    r = (F.smooth_l1_loss(obj[:, n:], reg, reduction="none", beta=0.1) * on[:, None]).sum() / on.sum().clamp(min=1)
    total = det + 2 * r
    parts = [det, r]
    for k, (z, kind) in enumerate(((wall, wall_kind), (block, block_kind))):
        ok = z > 0
        mu, logs = col[:, 2 * k], col[:, 2 * k + 1].clamp(-5, 2)
        err = (mu - (z.clamp(min=1).log() - 5.5)).abs()
        parts.append((err * ok).sum() / ok.sum())
        # Along one wall, neighbouring columns must change by the right amount: that is what gives the wall's direction.
        rise = z.clamp(min=1).log().diff(dim=1)
        same = ok[:, 1:] & ok[:, :-1] & (rise.abs() < 0.1)
        total = total + 8 * ((mu.diff(dim=1) - rise).abs() * same).sum() / same.sum().clamp(min=1)
        total = total + (((err / logs.exp() + logs) * ok).sum() / ok.sum()) + err[ok].mean()
        rare = torch.where(kind == 0, 1.0, 4.0) * ok * real_look[:, None]
        ce = F.cross_entropy(col[:, 4 + k * KINDS : 4 + (k + 1) * KINDS], kind.long(), reduction="none")
        total = total + 0.5 * (ce * rare).sum() / rare.sum().clamp(min=1)
    want = torch.stack([(4 * angle).cos(), (4 * angle).sin()], 1)
    miss = (compass[:, :2] - want).norm(dim=1)
    logs = compass[:, 2].clamp(-5, 2)
    total = total + (miss / logs.exp() + logs).mean() + miss.mean()
    parts.append(miss.mean() / 4)
    bce = F.binary_cross_entropy_with_logits(slime, slime_area, reduction="none").mean((1, 2))
    parts.append((bce * real_look).sum() / real_look.sum().clamp(min=1))
    total = total + 4 * parts[-1]
    return total, parts


class Frames(torch.utils.data.IterableDataset):
    def __init__(self, files, pal, batch, steps, far_weight=1.0):
        self.files, self.pal, self.batch, self.steps, self.far_weight = files, pal, batch, steps, far_weight

    def __iter__(self):
        info = torch.utils.data.get_worker_info()
        rng = np.random.default_rng(np.random.SeedSequence([torch.initial_seed() % 2**32, info.id]))
        data = [np.load(f, mmap_mode="r") for f in self.files]
        data = [d[: int(np.argmin(d["map"])) if (d["map"] == 0).any() else len(d)] for d in data]  # a shard may have stopped early
        for _ in range(self.steps // info.num_workers):
            r = np.stack([(d := data[rng.integers(len(data))])[rng.integers(len(d))] for _ in range(self.batch)])
            flip = rng.random(self.batch) < 0.5
            r["pixels"][flip] = r["pixels"][flip][:, :, ::-1]
            for f in ("wall", "block", "wall_kind", "block_kind"):
                r[f][flip] = r[f][flip][:, ::-1]
            r["slime"][flip] = r["slime"][flip][:, :, ::-1]
            angle = r["pose"][:, 2] * np.where(flip, -1, 1)
            r["objects"]["cx"][flip] = 319 - r["objects"]["cx"][flip]
            pal = np.repeat(self.pal[None], self.batch, 0) * rng.uniform(0.7, 1.4, (self.batch, 1, 1)) * rng.uniform(0.92, 1.08, (self.batch, 1, 3))
            hurt = rng.random(self.batch) < 0.12  # the screen flashes red when hit and yellow on pickup
            tint = np.where(rng.random((self.batch, 1, 1)) < 0.5, [[[1.0, 0, 0]]], [[[0.85, 0.73, 0.27]]])
            mix = (hurt * rng.uniform(0.1, 0.6, self.batch))[:, None, None]
            pal = np.clip(pal * (1 - mix) + tint * mix, 0, 1).astype(np.float32)
            x = pal[np.arange(self.batch)[:, None, None], r["pixels"]].transpose(0, 3, 1, 2)
            yield [torch.from_numpy(np.ascontiguousarray(a)) for a in (x, *targets(r["objects"], self.far_weight), r["wall"], r["block"], r["wall_kind"], r["block_kind"], r["real_look"], r["real_things"], angle.astype(np.float32), r["slime"].astype(np.float32) / 16)]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data", type=pathlib.Path, nargs="+", required=True, help="folders of picture sets")
    p.add_argument("--wad", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--steps", type=int, default=8000)
    p.add_argument("--batch", type=int, default=32)
    p.add_argument("--lr", type=float, default=3e-3)
    p.add_argument("--workers", type=int, default=2)
    p.add_argument("--width", type=int, default=32, help="channels in the first layers; a wider network is slower")
    p.add_argument("--far-weight", type=float, default=1.0, help="how much more a missed enemy beyond 300 units costs")
    p.add_argument("--resume")
    p.add_argument("--stop", type=pathlib.Path, help="the run saves and ends within 100 steps of this file appearing")
    p.add_argument("--slime-only", action="store_true", help="train the slime output and leave everything else as resumed")
    p.add_argument("--device", default="cuda" if torch.cuda.is_available() else "cpu")
    a = p.parse_args()
    net = Perception(a.width).to(a.device)
    if a.resume:
        net.load_state_dict(torch.load(a.resume, map_location=a.device, weights_only=True), strict=False)
    if a.slime_only:
        net.eval()  # keeps the running averages of the shared layers as they are
        net.requires_grad_(False)
        net.slime.train().requires_grad_(True)
    opt = torch.optim.AdamW([q for q in net.parameters() if q.requires_grad], a.lr, weight_decay=0.01)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, a.lr, total_steps=a.steps + 1, pct_start=0.05 if a.resume else 0.1)
    pal = palette(a.wad).astype(np.float32) / 255
    loader = torch.utils.data.DataLoader(Frames(sorted(f for d in a.data for f in d.rglob("*.npy")), pal, a.batch, a.steps, a.far_weight), None, num_workers=a.workers, prefetch_factor=4)
    start, run = time.time(), None
    for i, b in enumerate(loader):
        b = [t.to(a.device) for t in b]
        loss, parts = losses(*net(b[0]), *b[1:])
        loss = 4 * parts[-1] if a.slime_only else loss
        opt.zero_grad()
        loss.backward()
        torch.nn.utils.clip_grad_norm_(net.parameters(), 5.0)
        opt.step()
        sched.step()
        v = np.array([loss.item(), *[q.item() for q in parts]])
        run = v if run is None else 0.98 * run + 0.02 * v
        if i % 100 == 0:
            print(f"{i} {time.time() - start:.0f}s loss {run[0]:.3f} det {run[1]:.3f} reg {run[2]:.3f} wall {run[3]:.3f} block {run[4]:.3f} compass {np.degrees(run[5]):.2f} slime {run[6]:.4f}", flush=True)
        stop = i % 100 == 0 and a.stop is not None and a.stop.exists()
        if i % 2000 == 1999 or stop:
            torch.save(net.state_dict(), a.out)
        if i % 5000 == 4999:
            shutil.copyfile(a.out, f"{a.out}.{i + 1}")
        if stop:
            print(f"stopped at step {i}", flush=True)
            return
    torch.save(net.state_dict(), a.out)


if __name__ == "__main__":
    main()
