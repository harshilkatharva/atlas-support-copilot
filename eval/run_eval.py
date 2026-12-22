"""CLI and public module entrypoint for `python -m eval.run_eval`."""

from eval.runner import main, run_evaluation

if __name__ == "__main__":
    raise SystemExit(main())

__all__ = ["main", "run_evaluation"]
