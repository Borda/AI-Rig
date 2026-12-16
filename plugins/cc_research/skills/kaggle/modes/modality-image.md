<!-- file: modality-image.md — consumers: modality-dispatch.md -->

### `image` — 2D images (default)

Setup: no extra installs needed.

```python
# %%
# show_images: grid of N samples with label overlay
def show_images(df, n=9, img_dir=PATH_DATASET):
    sample = df.sample(min(n, len(df)))  # a table shorter than n shows every row instead of raising
    n_cols = 3
    n_rows = max(1, (len(sample) + n_cols - 1) // n_cols)
    fig, axes = plt.subplots(n_rows, n_cols, figsize=(16, 4 * n_rows))
    for ax in axes.flat[len(sample) :]:
        ax.axis("off")
    for ax, (_, row) in zip(axes.flat, sample.iterrows()):
        img = plt.imread(os.path.join(img_dir, row["image_id"]))  # adapt column name
        ax.imshow(img)
        ax.set_title(str(row.get("label", "")), fontsize=8)
        ax.axis("off")
    plt.tight_layout()
    plt.show()


_ = show_images(df_train)
```

Optional dimension scatter (when image sizes vary):

```python
# %%
from PIL import Image

df_train["w"], df_train["h"] = zip(
    *[Image.open(os.path.join(PATH_DATASET, r["image_id"])).size for _, r in df_train.iterrows()]
)
_ = df_train.plot.scatter("w", "h", alpha=0.3, title="Image dimensions")
```
