<!-- file: modality-image-3d.md — consumers: modality-dispatch.md -->

### `image-3d` — volumetric / TIFF stacks / medical imaging

Setup cell (add to notebook setup `# %%`):

```python
# %%
# ! pip install -q tifffile imagecodecs ipywidgets
# ! pip list | grep -E 'tifffile|ipywidgets'
```

Imports (add to imports `# %%`):

```python
import colorsys
import tifffile
import ipywidgets as widgets
from ipywidgets import interact, IntSlider, FloatSlider
from matplotlib.colors import ListedColormap
```

Load one volume:

```python
# %%
def load_volume(sample_id):
    img = tifffile.imread(os.path.join(PATH_DATASET, "train_images", f"{sample_id}.tif"))
    mask = tifffile.imread(os.path.join(PATH_DATASET, "train_labels", f"{sample_id}.tif"))
    return img, mask


sample_id = df_train.iloc[0]["id"]  # adapt column name
vol, mask_vol = load_volume(sample_id)
print(f"Volume: {vol.shape} {vol.dtype}  |  Mask: {mask_vol.shape}  labels: {np.unique(mask_vol)}")
```

Interactive 3-plane viewer + mask overlay:

```python
# %%
# one color bin per label actually present, binned by rank in the integer dtype (a float cast merges 64-bit ids above 2**53)
_MASK_LABELS = np.unique(mask_vol)
_MASK_COLORS = ["lightgray", "yellow", "cyan", "red"][: len(_MASK_LABELS)]
if len(_MASK_LABELS) > len(_MASK_COLORS):
    # Spread adjacent ranks around the hue circle without quantizing them to a fixed lookup table.
    _MASK_COLORS = [colorsys.hsv_to_rgb((i * 0.61803398875) % 1, 0.85, 1.0) for i in range(len(_MASK_LABELS))]
_MASK_CMAP = ListedColormap(_MASK_COLORS)
# Color integer ranks directly so large segmentations retain their full index width.


def mask_colors(mask):
    return _MASK_CMAP(np.searchsorted(_MASK_LABELS, mask))  # label -> rank among the present labels


def show_volume(vol, mask_vol, z, y, x, mask_alpha):
    vZ, vY, vX = vol.shape[:3]
    fig = plt.figure(figsize=(14, 14))
    ax_xy = fig.add_subplot(2, 2, 1)
    ax_yz = fig.add_subplot(2, 2, 2)
    ax_xz = fig.add_subplot(2, 2, 3)
    ax_3d = fig.add_subplot(2, 2, 4, projection="3d")

    for ax, sl, msl, title in [
        (ax_xy, vol[z, :, :], mask_vol[z, :, :], f"Axial z={z}"),
        (ax_yz, vol[:, :, x], mask_vol[:, :, x], f"Sagittal x={x}"),
        (ax_xz, vol[:, y, :], mask_vol[:, y, :], f"Coronal y={y}"),
    ]:
        ax.imshow(sl, cmap="gray")
        ax.imshow(mask_colors(msl), alpha=mask_alpha, interpolation="nearest")
        ax.set_title(title)
        ax.axis("off")

    Yg, Xg = np.meshgrid(np.arange(vY), np.arange(vX), indexing="ij")
    Ys, Zs = np.meshgrid(np.arange(vY), np.arange(vZ), indexing="ij")
    Xc, Zc = np.meshgrid(np.arange(vX), np.arange(vZ), indexing="ij")
    ax_3d.plot_surface(Xg, Yg, np.full_like(Xg, z), color="r", alpha=0.15)
    ax_3d.plot_surface(np.full_like(Ys, x), Ys, Zs, color="b", alpha=0.10)
    ax_3d.plot_surface(Xc, np.full_like(Xc, y), Zc, color="g", alpha=0.10)
    ax_3d.set(xlabel="X", ylabel="Y", zlabel="Z")
    ax_3d.set_title("Slice planes")
    plt.tight_layout()
    plt.show()


interact(
    lambda z, y, x, mask_alpha: show_volume(vol, mask_vol, z, y, x, mask_alpha),
    z=IntSlider(min=0, max=vol.shape[0] - 1, step=1, value=vol.shape[0] // 2, description="Z-slice"),
    y=IntSlider(min=0, max=vol.shape[1] - 1, step=1, value=vol.shape[1] // 2, description="Y-slice"),
    x=IntSlider(min=0, max=vol.shape[2] - 1, step=1, value=vol.shape[2] // 2, description="X-slice"),
    mask_alpha=FloatSlider(min=0.0, max=1.0, step=0.05, value=0.3, description="Mask α"),
)
```

Volume statistics:

```python
# %%
print(f"Volume: min={vol.min()}, max={vol.max()}, mean={vol.mean():.2f}")
label_counts = dict(zip(*np.unique(mask_vol, return_counts=True)))
print(f"Mask labels: {label_counts}")
_ = pd.Series(label_counts).plot(kind="bar", title="Label voxel counts")
```
