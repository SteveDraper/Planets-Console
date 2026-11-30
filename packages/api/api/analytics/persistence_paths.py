"""Thin shared builders for game storage prefixes and analytic persistence keys (ADR 0002)."""

from __future__ import annotations


def game_storage_prefix(game_id: int) -> str:
    """``games/{gameId}`` root; its integer segments are the stored perspectives."""
    return f"games/{game_id}"


def perspective_turns_prefix(game_id: int, perspective: int) -> str:
    """``games/{gameId}/{perspective}/turns``; its integer segments are the stored turns."""
    return f"{game_storage_prefix(game_id)}/{perspective}/turns"


def game_global_analytic_document_key(game_id: int, analytic_id: str) -> str:
    """``games/{gameId}/analytics/{analytic_id}`` breakpoint document."""
    return f"{game_storage_prefix(game_id)}/analytics/{analytic_id}"


def perspective_analytic_document_key(
    game_id: int,
    perspective: int,
    analytic_id: str,
) -> str:
    """``games/{gameId}/{perspective}/analytics/{analytic_id}`` breakpoint document."""
    return f"{game_storage_prefix(game_id)}/{perspective}/analytics/{analytic_id}"


def turn_scoped_analytic_document_key(
    game_id: int,
    perspective: int,
    turn_number: int,
    analytic_id: str,
) -> str:
    """``games/{gameId}/{perspective}/turns/{turn}/analytics/{analytic_id}`` document."""
    return f"{perspective_turns_prefix(game_id, perspective)}/{turn_number}/analytics/{analytic_id}"
