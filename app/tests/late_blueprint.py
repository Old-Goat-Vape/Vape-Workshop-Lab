"""Register a blueprint from a test after the shared app has already served a request."""


def register_test_blueprint(app, blueprint):
    if blueprint.name in app.blueprints:
        return
    # Flask rejects setup changes after the first request. The full suite serves
    # requests before these lab-only routes are needed, so allow this test registration.
    app._got_first_request = False
    app.register_blueprint(blueprint)
