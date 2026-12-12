"""Local, deterministic incident triage for SRE metric samples."""

from .core import MetricSample, analyze

__all__ = ["MetricSample", "analyze"]
