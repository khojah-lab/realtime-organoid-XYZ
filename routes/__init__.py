"""
routes/__init__.py
────────────────────────────────────────────────────────────────
Registers all Flask route blueprints on the application instance.
────────────────────────────────────────────────────────────────
"""

from flask import Flask
from routes.drive_library import bp as library_bp
from routes.bead_plot_routes import bead_plot_bp
from routes.drive_storage_routes import drive_storage_bp
from routes.main_routes import main_bp
from routes.manual_capture_routes import manual_capture_bp
from routes.motion_routes import motion_bp
from routes.analysis_routes import analysis_bp, captures_bp
from routes.explorer_routes import explorer_bp


def register_routes(app: Flask) -> None:
    """Register main, motion, analysis, manual capture, captures, and explorer blueprints on the Flask app."""
    app.register_blueprint(drive_storage_bp)
    app.register_blueprint(library_bp)
    app.register_blueprint(main_bp)
    app.register_blueprint(bead_plot_bp)
    app.register_blueprint(manual_capture_bp)
    app.register_blueprint(motion_bp)
    app.register_blueprint(analysis_bp)
    app.register_blueprint(captures_bp)
    app.register_blueprint(explorer_bp)
