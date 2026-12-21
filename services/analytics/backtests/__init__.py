"""Measurements on the loaded history that the answers rely on.

Each module measures one set of figures for a period and returns them in the
form the answering module reads (services/analytics/calibrations.py). The
nightly cycle runs them on a period that moves with the data
(services/analytics/recalibrate.py); the scripts in scripts/backtest_*.py run
them for a period given by hand.
"""
