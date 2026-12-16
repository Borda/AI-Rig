<!-- file: modality-point-cloud.md — consumers: modality-dispatch.md -->

### `point-cloud` — 3D point sets

Setup cell:

```python
# %%
# ! pip install -q open3d
# ! python -c "import open3d; print(open3d.__version__)"
```

```python
# %%
import open3d as o3d


def show_pcd(path, n_points=50_000):
    pcd = o3d.io.read_point_cloud(str(path))
    pts = np.asarray(pcd.points)[:n_points]
    fig = plt.figure(figsize=(10, 7))
    ax = fig.add_subplot(111, projection="3d")
    ax.scatter(pts[:, 0], pts[:, 1], pts[:, 2], s=0.1, alpha=0.5)
    ax.set_title(str(path))
    plt.tight_layout()
    plt.show()


matches = sorted(Path(PATH_DATASET).glob("**/*.pcd"))
if not matches:
    raise FileNotFoundError(f"No .pcd files under {PATH_DATASET}")
sample_path = matches[0]
show_pcd(sample_path)
```
