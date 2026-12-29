"""A stand-in for the podman commands the image modules run, for tests.

Images live in the JSON file named by $FAKE_PODMAN_STATE as a list of
{"Id": ..., "RepoTags": [...]}; ``rmi`` removes a tag there and ``tag`` moves
one. ``kube down`` appends the file it is given to $FAKE_PODMAN_STATE.down.
Anything else fails loudly, so a test notices when a playbook starts using
more of podman.
"""

import json
import os
import sys

STATE = os.environ["FAKE_PODMAN_STATE"]


def main(args):
    with open(STATE) as fh:
        images = json.load(fh)

    def find(name):
        return [i for i in images if name == i["Id"] or name in i["RepoTags"]]

    if args[:2] == ["image", "ls"] and "-q" in args:
        print("\n".join(image["Id"] for image in images))
    elif args[:2] == ["image", "ls"]:
        print(json.dumps(find(args[2])))
    elif args[:2] == ["image", "inspect"]:
        print(json.dumps([image for name in args[2:] for image in find(name)]))
    elif args[:2] == ["image", "exists"]:
        return 0 if find(args[2]) else 1
    elif args[0] == "rmi":
        for image in find(args[1]):
            image["RepoTags"].remove(args[1])
        with open(STATE, "w") as fh:
            json.dump([image for image in images if image["RepoTags"]], fh)
    elif args[0] == "tag":
        (source,) = find(args[1])
        for image in find(args[2]):
            image["RepoTags"].remove(args[2])
        source["RepoTags"].append(args[2])
        with open(STATE, "w") as fh:
            json.dump(images, fh)
    elif args[:2] == ["kube", "down"]:
        with open(args[2]) as kube, open(f"{STATE}.down", "a") as down:
            down.write(kube.read())
    else:
        print(f"fake podman: unexpected command {args}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
