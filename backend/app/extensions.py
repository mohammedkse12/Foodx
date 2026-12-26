"""Shared Flask extensions.

Kept in their own module so models, blueprints and the application factory can
import them without creating circular imports.
"""
from flask_jwt_extended import JWTManager
from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()
jwt = JWTManager()
