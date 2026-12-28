# Running Heimdall: `heimdall new NAME`, `heimdall show NAME`, `heimdall check NAME HOST`.
# Other modules don't go through here: they load a target with HeimdallIO.load_target and apply it with HeimdallRules.
from Heimdall import HeimdallCLI
from Heimdall.HeimdallConfig import HeimdallConfig
from Heimdall.HeimdallIO import load_target, stale_rules_warning, write_template
from Heimdall.HeimdallTarget import KINDS, Target
from common.domains import is_valid_domain
from common.exit_codes import settings_or_exit
from common.path_scope import in_path_scope, path_excluded_by, split_path_entry
from common.path_settings import SCHEME_RE
from common.scope import covers, is_excluded
from common.scope_hints import bare_domains, half_closed
import re
import sys


def describe(target: Target) -> list[str]:
    # what `heimdall show` prints: everything a module will be held to, in the order of the file
    limits = [f"{kind} {target.rate_limit(kind):g}/s" for kind in KINDS if kind in target.rate_limits]
    limits += [f"http {target.http_per_website:g}/s for each website"] if target.http_per_website is not None else []
    limits += [f"http {part.rate:g}/s for {' and '.join(part.parts.exclude)}" + (" together" if len(part.parts.exclude) > 1 else "") for part in target.http_parts]
    lines = [
        f"target      {target.name}  ({target.path})",
        f"program     {target.platform or '-'}  {target.program_url or ''}".rstrip(),
        f"checked     {target.rules_checked}",
        f"scope       {', '.join(target.scope)}",
        f"excluded    {', '.join(target.scope_exclude) or '-'}",
        *(f"paths       only {entry}" for entry in target.paths.include),
        *(f"paths       not  {entry}" for entry in target.paths.exclude),
        f"ip ranges   {', '.join(target.ip_ranges) or '-'}",
        f"allowed     {', '.join(kind for kind in KINDS if target.allows(kind)) or 'nothing'}",
        f"not allowed {', '.join(kind for kind in KINDS if not target.allows(kind)) or '-'}",
        f"limits      {', '.join(limits) or 'none stated'}",
        f"headers     {', '.join(target.headers) or '-'}",
    ]
    if target.notes.strip():
        lines.append(f"notes       {target.notes.strip()}")
    return lines


def scope_answer(target: Target, host: str) -> tuple[bool, str]:
    # whether host is in the target's scope, and why, the way every module decides it (common.scope)
    host = host.strip().lower().rstrip(".")
    if not is_valid_domain(host):
        raise ValueError(f"{host!r} isn't a valid host name")
    entry = next((entry for entry in target.scope if covers(entry, host)), None)
    if entry is None:
        return False, f"{host} is out of scope: no scope entry covers it ({', '.join(target.scope)})"
    if is_excluded(host, target.scope_exclude):
        exclusion = next(exclusion for exclusion in target.scope_exclude if covers(exclusion, host))
        return False, f"{host} is out of scope: excluded by {exclusion}"
    return True, f"{host} is in scope ({entry})"


def address_answer(target: Target, address: str) -> tuple[bool, str]:
    # the same for a whole address, "https://" in front or not
    name, path = split_path_entry(SCHEME_RE.sub("", address.strip(), count=1))
    name = re.sub(r":\d+$", "", name)
    in_reach, answer = scope_answer(target, name)
    if not in_reach:
        return in_reach, answer
    name, rules = name.lower().rstrip("."), (target.paths,)
    closed_by = path_excluded_by(rules, name, path)
    if closed_by is not None:
        return False, f"{name}{path} is out of scope: excluded by {closed_by}"
    if not in_path_scope(rules, name, path):
        return False, f"{name}{path} is out of scope: of {name}, only {', '.join(target.paths.included(name))} is in it (a page in scope may still load it, or send on to it)"
    return True, f"{name}{path} is in scope ({answer.rpartition('(')[2]}"


def run(args, config: HeimdallConfig) -> int:
    if args.command == "new":
        path = write_template(args.target, config)
        print(f"created {path}: fill in the scope and rules from the program's page, then check it with `heimdall show {args.target}`")
        return 0
    target = load_target(args.target, config)
    warning = stale_rules_warning(target, config.rules_max_age_days)
    if warning is not None:
        print(warning, file=sys.stderr)
    if args.command == "show":
        print("\n".join(describe(target)))
        for hint in bare_domains(target.scope, target.scope_exclude) + half_closed(target.scope, target.scope_exclude):
            print(f"note: {hint}", file=sys.stderr)
        return 0
    in_scope, answer = (address_answer if "/" in args.host else scope_answer)(target, args.host)
    print(answer)
    return 0 if in_scope else 1


def main() -> None:
    args = HeimdallCLI.parse_args()
    config = settings_or_exit("heimdall", lambda: HeimdallCLI.build_config(args))
    try:
        # Heimdall's whole job is checking files people write by hand, so a mistake is a message, not a traceback. And never
        # code 1, which is how `heimdall check` says "out of scope"
        code = run(args, config)
    except ValueError as error:
        print(f"heimdall: error: {error}", file=sys.stderr)
        code = 2
    sys.exit(code)


if __name__ == "__main__":
    # `python -m Heimdall.Heimdall`; the usual ways in are `heimdall` and `python -m Heimdall` (__main__.py)
    main()
