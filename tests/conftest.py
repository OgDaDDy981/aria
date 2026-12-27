"""Shared pytest fixtures ensuring singleton lifecycle state never leaks between tests."""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _restore_lifecycle_manager_state():
    from core.lifecycle import lifecycle_manager

    with lifecycle_manager._lock:
        saved = {
            "_shutdown_requested": lifecycle_manager._shutdown_requested,
            "_shutting_down": lifecycle_manager._shutting_down,
            "_shutdown_owner_tid": lifecycle_manager._shutdown_owner_tid,
            "auto_start_dependencies": lifecycle_manager.auto_start_dependencies,
            "stop_owned_dependencies_on_exit": lifecycle_manager.stop_owned_dependencies_on_exit,
            "keep_ollama_running": lifecycle_manager.keep_ollama_running,
            "stop_ollama_on_exit": lifecycle_manager.stop_ollama_on_exit,
            "everything_enabled": lifecycle_manager.everything_enabled,
            "manage_everything_lifecycle": lifecycle_manager.manage_everything_lifecycle,
            "start_everything_with_aria": lifecycle_manager.start_everything_with_aria,
            "manage_optional_services": lifecycle_manager.manage_optional_services,
            "auto_reclaim_idle_resources": lifecycle_manager.auto_reclaim_idle_resources,
            "ollama_started_by_aria": lifecycle_manager.ollama_started_by_aria,
            "ollama_pid": lifecycle_manager.ollama_pid,
            "everything_started_by_aria": lifecycle_manager.everything_started_by_aria,
            "everything_pid": lifecycle_manager.everything_pid,
        }
    yield
    with lifecycle_manager._lock:
        for attr, val in saved.items():
            setattr(lifecycle_manager, attr, val)
        lifecycle_manager._shutdown_done_event.set()
