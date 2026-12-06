"""Sample observations for the documented workflow."""
import numpy as np


def observation(i, rng):
    reference = rng.uniform(135, 420)
    relative = rng.normal(0.009, 0.015)
    if i in (11, 26, 85, 131, 152, 169):
        relative += (1 if i % 3 else -1) * (0.08 + i % 13 * 0.006)
    return {"reference_lux": reference, "measured_lux": reference * (1 + relative)}


def sample_rows():
    rng = np.random.default_rng(770)
    rows = []
    for i in range(180):
        fields = observation(i, rng)
        values = {key: value.item() if isinstance(value, np.generic) else value for key, value in fields.items()}
        rows.append({"id": f"dock-light-{i + 1:03d}", **values})
    return rows
