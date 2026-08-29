from __future__ import annotations

from scripts.quant_sync import build_parser, cmd_corporate_actions


def test_corporate_actions_command_is_registered() -> None:
    args = build_parser().parse_args(
        [
            "corporate-actions",
            "--start",
            "20160101",
            "--end",
            "20260827",
        ]
    )

    assert args.func is cmd_corporate_actions
    assert args.start == "20160101"
    assert args.end == "20260827"
