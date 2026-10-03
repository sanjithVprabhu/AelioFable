import argparse
import socket

import pytest

from aelio import cli_app


def test_port_must_be_in_range():
    assert cli_app._port("8787") == 8787
    for bad in ("0", "65536", "99999", "http"):
        with pytest.raises(argparse.ArgumentTypeError):
            cli_app._port(bad)


def test_serve_refuses_a_busy_port_before_touching_the_workspace(tmp_path, capsys):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        port = s.getsockname()[1]
        args = argparse.Namespace(host="127.0.0.1", port=port, workspace=str(tmp_path / "ws"),
                                  provider="fixture", demo=False, latency_scale=1.0,
                                  log_level="info")
        assert cli_app._cmd_serve(args) == 2
    assert "--port" in capsys.readouterr().err
    assert not (tmp_path / "ws").exists()
