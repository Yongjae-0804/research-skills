"""Run a headless, deterministic MuJoCo joint-control comparison."""
import argparse
import csv
from pathlib import Path

import mujoco
import numpy as np

MODEL = Path(__file__).with_name("arm.xml")
TARGET = 0.5
KP = 2.0
DAMPING = (0.10, 0.60)
DURATION = 2.0


def trajectory(model, kd):
    data = mujoco.MjData(model)
    steps = round(DURATION / model.opt.timestep)
    samples = np.empty((steps + 1, 2))
    samples[0] = [0.0, data.qpos[0]]
    for step in range(1, steps + 1):
        data.ctrl[0] = KP * (TARGET - data.qpos[0]) - kd * data.qvel[0]
        mujoco.mj_step(model, data)
        samples[step] = [data.time, data.qpos[0]]
    if not np.isfinite(samples).all():
        raise ArithmeticError("Simulation returned a non-finite state.")
    return samples


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    args = parser.parse_args()
    model = mujoco.MjModel.from_xml_path(str(MODEL))
    with args.csv.open("x", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(["kd_Nm_s_per_rad", "time_s", "target_rad", "angle_rad"])
        for kd in DAMPING:
            samples = trajectory(model, kd)
            writer.writerows((kd, f"{t:.6f}", TARGET, q) for t, q in samples)
            overshoot = 100 * max(0, samples[:, 1].max() - TARGET) / TARGET
            print(f"Kd={kd:.2f}, peak overshoot={overshoot:.2f}%, final angle={samples[-1, 1]:.6f} rad")


if __name__ == "__main__":
    main()
