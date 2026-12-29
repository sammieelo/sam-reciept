"""Finds out what is already running on this computer, so two copies never get confused."""
import json
import urllib.error
import urllib.request

from . import config, security


def running():
    """'none', 'this' copy, or 'other': an older copy, or one from another folder."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{config.PORT}/healthz", timeout=3) as res:
            return "this" if json.loads(res.read(1000)).get("copy") == security.instance_id() else "other"
    except (ConnectionError, TimeoutError):
        return "none"
    except urllib.error.HTTPError:
        return "other"
    except urllib.error.URLError as e:
        return "none" if isinstance(e.reason, (ConnectionError, TimeoutError)) else "other"
    except (ValueError, AttributeError, OSError):
        return "other"


OTHER = f"""
  Another copy of the receipt system is already running.

  1. Close every black window, including this one.
  2. Double-click start in this folder only:
     {config.ROOT}
"""
