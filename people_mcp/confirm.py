"""Human confirmation step for staged org changes. Not an MCP tool, on purpose.

The agent proposes through MCP (`propose_org_change`). A person reviews and
confirms here, under their own bound identity:

    PEOPLE_MCP_CALLER=census_hrbp python -m people_mcp.confirm show <proposal_id>
    PEOPLE_MCP_CALLER=census_hrbp python -m people_mcp.confirm confirm <proposal_id> <token>

Both commands go through PeopleService, so RBAC, scope and the audit log apply.
"""
from __future__ import annotations

import argparse
import json
import sys

from .domain import AccessDenied
from .rbac import caller_from_env
from .service import PeopleService


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    show = sub.add_parser("show", help="print a proposal for review (no token)")
    show.add_argument("proposal_id")
    conf = sub.add_parser("confirm", help="commit a reviewed proposal to staged_changes")
    conf.add_argument("proposal_id")
    conf.add_argument("confirmation_token")
    args = ap.parse_args(argv)

    try:
        principal = caller_from_env()
        service = PeopleService.from_settings()
        if args.cmd == "show":
            out = service.get_org_change(principal, proposal_id=args.proposal_id)
        else:
            out = service.confirm_org_change(
                principal, proposal_id=args.proposal_id, confirmation_token=args.confirmation_token
            )
    except (AccessDenied, ValueError) as exc:
        print(f"people-mcp-confirm: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(out, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
