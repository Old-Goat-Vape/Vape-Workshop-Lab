"""Register a blueprint from a test after the shared app has already served a request."""


def register_test_blueprint(app, blueprint):
    if blueprint.name in app.blueprints:
        return
    # Flask rejects setup changes after the first request. The full suite serves
    # requests before these lab-only routes are needed, so allow this test registration.
    app._got_first_request = False
    app.register_blueprint(blueprint)


def register_lab_blueprints_for_tests(
    app,
    *,
    library=True,
    recipes=False,
    mix=False,
    production_jobs=True,
    supplier_prices=True,
    master_admin=False,
):
    """Lab routes are not mounted when TVW_ENABLE_LAB_MODULES is false at import time."""
    if library:
        from routes.library_main import library_bp

        register_test_blueprint(app, library_bp)
    if recipes:
        from routes.recipes import recipes_bp

        register_test_blueprint(app, recipes_bp)
    if mix:
        from routes.mix import mix_bp

        register_test_blueprint(app, mix_bp)
    if production_jobs:
        from routes.production_jobs import production_jobs_bp

        register_test_blueprint(app, production_jobs_bp)
    if supplier_prices:
        from routes.lab_supplier_prices import supplier_prices_bp

        register_test_blueprint(app, supplier_prices_bp)
    if master_admin:
        try:
            from routes.master_admin_console import master_admin_bp
        except Exception:
            master_admin_bp = None
        if master_admin_bp is not None:
            register_test_blueprint(app, master_admin_bp)