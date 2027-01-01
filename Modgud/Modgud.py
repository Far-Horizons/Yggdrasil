# Running Modgud: `modgud show NAME` says what each server of a target can take, `modgud forget NAME SERVER` lets one be asked at full speed again.
# What she knows goes to stdout, remarks to stderr. Learning happens in ModgudKnowledge, which Bifrost uses for every request.
from Modgud import ModgudCLI
from Modgud.ModgudConfig import ModgudConfig
from Modgud.ModgudKnowledge import Knowledge
from Modgud.ModgudLearning import Known
from common import exit_codes
from common.exit_codes import settings_or_exit, usage_error
from common.text import safe
from datetime import datetime, timezone
import sys


def say(text: str, file=None) -> None:
    # a server's name comes from outside
    print(safe(text), file=file)


def counted(many: int, what: str) -> str:
    return f"{many:,} {what if many == 1 else what + 's'}"


def who(known: Known) -> str:
    return f"{known.name} ({', '.join(known.addresses)})" if known.name and known.addresses != (known.name,) else ", ".join(known.addresses)


def in_words(known: Known, rest: float, config: ModgudConfig) -> str:
    when = datetime.fromtimestamp(known.refused_at, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    if known.rate is None:
        text = f"no limit: when it refused us last, on {when}, it had got fewer than {counted(config.least_requests, 'request')} in a minute"
    else:
        text = (f"at most {known.rate * 60:,.1f} requests per minute. It refused us {counted(known.refusals, 'time')}, the last time on {when} after {known.asked:,} in a minute. "
                f"{config.more:g} times as many after {counted(known.wait - known.good, 'more good day')}")
    return f"{who(known)}: {text}" + (f". Left alone for {rest:,.0f} more seconds" if rest else "")


def show(knowledge: Knowledge) -> None:
    servers, resting = knowledge.servers(), knowledge.resting()
    for known in servers:
        say(in_words(known, knowledge.rest_left(known.addresses), knowledge.config))
    told = {one for known in servers for one in (known.name, *known.addresses)}
    for one, seconds in sorted(resting.items()):
        if one not in told:
            say(f"{one}: left alone for {seconds:,.0f} more seconds")
    say(f"{counted(len(servers), 'server')} refused us before" if servers else "no server refused us because of our speed", file=sys.stderr)


def forget(knowledge: Knowledge, servers: list[str] | None) -> None:
    """servers: addresses or names; None: every one of them."""
    there = knowledge.servers()
    unknown = [one for one in servers or () if not any(one in (known.name, *known.addresses) for known in there)]
    if unknown:
        usage_error("modgud", f"nothing is known about {', '.join(unknown)}; modgud show says which servers there are")
    for known in there:
        if servers is None or not {known.name, *known.addresses}.isdisjoint(servers):
            knowledge.forget(known)
            say(f"forgot {who(known)}")


def main() -> None:
    args = ModgudCLI.parse_args()
    config = settings_or_exit("modgud", lambda: ModgudCLI.build_config(args))
    knowledge = Knowledge(settings_or_exit("modgud", lambda: ModgudCLI.folder_of(args)), config)
    try:
        if args.command == "show":
            show(knowledge)
        else:
            forget(knowledge, None if args.everything else args.servers)
    except OSError as error:
        usage_error("modgud", error)
    except KeyboardInterrupt:
        sys.exit(exit_codes.STOPPED)


if __name__ == "__main__":
    main()
