<!-- file: modality-tabular.md — consumers: modality-dispatch.md -->

### `tabular` — structured / CSV only

Setup: no extra installs beyond pandas.

```python
# %%
# shape, dtypes, missing values
print(df_train.shape)
display(df_train.describe())
print(df_train.isnull().sum().sort_values(ascending=False).head(20))
```

```python
# %%
import seaborn as sns

num_cols = df_train.select_dtypes("number").columns.tolist()
if not num_cols:
    print("No numeric columns: correlation heatmap skipped")  # seaborn cannot draw an empty matrix
elif len(num_cols) <= 20:
    fig, ax = plt.subplots(figsize=(len(num_cols), len(num_cols)))
    sns.heatmap(df_train[num_cols].corr(), annot=True, fmt=".2f", ax=ax)
    ax.set_title("Feature correlation")
    plt.tight_layout()
    plt.show()
```

```python
# %%
# Target distribution
_ = df_train[TARGET_COL].value_counts().plot(kind="bar", title="Target distribution")
```
