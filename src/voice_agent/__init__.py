"""AI voice agent for a technical-support call centre: Asterisk + local speech + the Helpdesk Agent's brain."""


def main() -> None:
    from .server import main as run

    run()
