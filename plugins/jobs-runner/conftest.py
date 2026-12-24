"""Keep collection away from the Modal app, which needs the ``modal`` package only the pinned CLI installs."""

collect_ignore = ["bin/_jobs/remote/modal_app.py"]
