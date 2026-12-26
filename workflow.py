"""LeadPilot command-line entry point."""

from leadpilot.cli import main


if __name__ == "__main__":
    outcome = main()
    if outcome not in ("listed", "saved", "rejected", "cancelled"):
        raise SystemExit(1)
