import warnings

# asyncssh imports DSA classes that newer cryptography versions flag as deprecated; it is not our code and not actionable
warnings.filterwarnings("ignore", category=Warning, module=r"asyncssh.*")
"""J.A.R.V.I.S. — personal assistant core."""
__version__ = "0.1.0"
