#!/usr/bin/env python3
"""Makes an Android app out of an iPhone game by Scott Cawthon.

    ipa2apk.py [--portrait] GAME.ipa OUT.apk ENGINE.apk [MORE.apk ...]

Both kinds of apps were made with the same tool, Clickteam's Multimedia Fusion. The game itself is
only data: Application.cci on the iPhone and res/raw/application.ccn on Android, in nearly the same
format. It is played by an engine, which is the same in every Android game, except that each one
only has the parts that its own game needs. So this takes

- the data out of the iPhone game,
- the engine out of ENGINE.apk, an Android game by Scott Cawthon,
- and the parts of the engine that are missing there out of the other ones, MORE.apk.

Needs Python 3, apktool and openssl.
"""
import base64, hashlib, os, re, shutil, struct, subprocess, sys, tempfile, zipfile

FRAME, RULES, SOUNDS, LAST = 0x3333, 0x333D, 0x6668, 0x7F7F
EXPRESSIONS = {15, 22, 23, 27, 28, 45, 46, 52, 53, 54, 59, 62}  # parameters of rules that are calculated


def stop(text):
    raise SystemExit("ipa2apk: " + text)


# ── the game's data ──────────────────────────────────────────────────────────

def parts(data, at=0):
    """The data consists of parts, each with a kind, flags and a size; frames have parts again."""
    while at + 8 <= len(data):
        kind, flags, size = struct.unpack_from("<HHI", data, at)
        yield kind, flags, data[at + 8:at + 8 + size]
        at += 8 + size
        if kind == LAST:
            break


def part(kind, flags, body):
    return struct.pack("<HHI", kind, flags, len(body)) + body


def events(rule):
    """The conditions and actions of a rule: (is it a condition, code, bytes)"""
    at = 14
    for n in range(rule[2] + rule[3]):
        size, code = struct.unpack_from("<Hi", rule, at)
        yield n < rule[2], code, rule[at:at + size]
        at += size


def expressions(condition, event):
    at = 16 if condition else 14
    for _ in range(event[12]):
        size, kind = struct.unpack_from("<Hh", event, at)
        if kind in EXPRESSIONS:
            pos = at + 6
            while pos < at + size and (code := struct.unpack_from("<i", event, pos)[0]):
                yield code
                pos += struct.unpack_from("<H", event, pos + 4)[0]
        at += size


def convert_rules(body, used, leave_out):
    """Android wants to know how many rules there are before it reads them; the iPhone counts itself.
    Collects the codes of everything in them, and leaves out actions that no engine knows."""
    at = body.index(b"ERes") + 8
    head, blocks, total = body[:at], [], 0
    while body[at:at + 4] == b"ERev":
        size = struct.unpack_from("<I", body, at + 4)[0]
        old, new, pos, number = body[at + 8:at + 8 + size], b"", 0, 0
        while pos < size:
            step = -struct.unpack_from("<h", old, pos)[0]
            if step < 14:
                stop("the rules of this game look different than expected")
            rule, kept, actions = old[pos:pos + step], [], 0
            for condition, code, event in events(rule):
                if not condition and code in leave_out:
                    continue
                used["condition" if condition else "action"].add(code)
                used["expression"].update(expressions(condition, event))
                actions += not condition
                kept.append(event)
            if actions != rule[3]:
                length = 14 + sum(map(len, kept))
                rule = struct.pack("<hBB", -length, rule[2], actions) + rule[4:14] + b"".join(kept)
            new += rule
            pos += step
            number += 1
        blocks.append(b"ERev" + struct.pack("<II", len(new), number) + new)
        total += number
        at += 8 + size
    return head + struct.pack("<I", total) + b"".join(blocks) + body[at:]


def convert_data(data, leave_out=()):
    """The data for Android, the sounds {number: wav}, and which codes the rules use"""
    if data[:4] not in (b"PAME", b"PAMU"):
        stop("this is not a game made with Multimedia Fusion")
    out, sounds = bytearray(data[:16]), {}
    used = {"condition": set(), "action": set(), "expression": set()}
    for kind, flags, body in parts(data, 16):
        if kind == FRAME:
            body = b"".join(part(k, f, convert_rules(b, used, leave_out) if k == RULES else b) for k, f, b in parts(body))
        if kind == SOUNDS:  # on Android, they are files of their own
            count, entries, pos = struct.unpack_from("<HH", body), [], 4
            for _ in range(count[1]):
                number, length = struct.unpack_from("<HH", body, pos)
                pos += 4 + length * (2 if data[:4] == b"PAMU" else 1)
                duration, size = struct.unpack_from("<II", body, pos)
                wav = body[pos + 8:pos + 8 + size]
                pos += 8 + size
                rate = struct.unpack_from("<I", wav, 24)[0] if wav[:4] == b"RIFF" else 44100
                sounds[number] = wav
                # 32: long ones are played from the file instead of being kept in memory
                entries.append(struct.pack("<HHII", number, 32 if len(wav) > 900_000 else 0, duration, rate))
            body = struct.pack("<HH", *count) + b"".join(entries)
        out += part(kind, flags, body)
    return bytes(out), sounds, used


# ── the engine ───────────────────────────────────────────────────────────────

# Where the engine chooses the class for a code: file, name of the method, field with the code
FACTORY = {"condition": ("Conditions/CCnd", "evtCode"), "action": ("Actions/CAct", "evtCode"), "expression": ("Expressions/CExp", "code")}


class Engine:
    """An Android game, unpacked by apktool"""

    def __init__(self, folder):
        self.folder, self.texts = folder, {}
        with open(os.path.join(folder, "res", "raw", "application.ccn"), "rb") as f:
            self.build = struct.unpack("<16s", f.read(16))[0][12:]  # of the tool it was made with
        self.build = struct.unpack("<I", self.build)[0]
        self.known = {what: self.read_factory(what) for what in FACTORY}

    def path(self, name):
        return os.path.join(self.folder, "smali", name + ".smali")

    def text(self, name):
        if name not in self.texts:
            try:
                with open(self.path(name)) as f:
                    self.texts[name] = f.read()
            except FileNotFoundError:
                self.texts[name] = None
        return self.texts[name]

    def read_factory(self, what):
        """{code: class} from its two lists: exact codes, and codes without the kind of object"""
        name = FACTORY[what][0]
        body = re.search(r"\.method public static create\(.*?\.end method", self.text(name), re.S)[0]
        exact, masks = {}, {}
        for kind, table in re.findall(r"(sparse|packed)-switch [vp]\d+, (:\w+)", body):
            start, block = re.search(re.escape(table) + rf"\n\s*\.{kind}-switch ?(\S*)\n(.*?)\.end {kind}-switch", body, re.S).groups()
            if kind == "sparse":
                cases = [(int(code, 16), label) for code, label in re.findall(r"(-?0x[0-9a-f]+) -> (:\w+)", block)]
            else:
                cases = [(int(start, 16) + n, label) for n, label in enumerate(re.findall(r":\w+", block))]
            found = masks if all(code & 0xFFFF == 0 for code, _ in cases) else exact
            for code, label in cases:
                after = body[re.search(r"^\s*" + label + r"$", body, re.M).end():]
                first = re.search(r"^\s*(new-instance [vp]\d+, L([^;]+);|goto\S* :\w+|if-eqz .*|return.*)", after, re.M)
                if first[2] or code not in found:
                    found[code] = first[2]
        return exact, masks

    def class_for(self, what, code):
        exact, masks = self.known[what]
        if code in exact:
            return exact[code]
        return masks.get(code & ~0xFFFF if code >= 0 else -(-code + 0xFFFF & ~0xFFFF), "the extension")

    def member(self, name, member):
        """Is there such a method or field, here or in a class above?"""
        while (text := self.text(name)) is not None:
            if re.search(r"^\.(method|field)[^\n]* " + re.escape(member) + r"(\s|$)", text, re.M):
                return True
            name = re.search(r"^\.super L([^;]+);", text, re.M)[1]
        # Classes of Android itself can't be looked into; Object has none of the engine's methods
        return name != "java/lang/Object" and name.split("/")[0] in ("java", "android", "javax", "org", "dalvik")


def references(text):
    return set(re.findall(r"L([\w/$]+);->([\w<>$]+(?:\([^)]*\)\[*(?:[A-Z]|L[^;]+;)|:\[*(?:L[^;]+;|[A-Z])))", text))


def take_class(base, donor, name, report):
    """Copies a class, and everything it needs that the engine doesn't have"""
    if base.text(name) is not None or donor.text(name) is None:
        return
    text = base.texts[name] = donor.text(name)
    report.append(name)
    for other in set(re.findall(r"L((?:[A-Z]\w+)/[\w/$]+);", text)):
        take_class(base, donor, other, report)
    take_members(base, donor, text, report)


def take_members(base, donor, text, report):
    for name, member in sorted(references(text)):
        if base.text(name) is None or base.member(name, member) or donor.text(name) is None:
            continue
        found = re.search(r"^\.method[^\n]* " + re.escape(member) + r"\n.*?^\.end method\n", donor.text(name), re.S | re.M) or \
            re.search(r"^\.field[^\n]* " + re.escape(member) + r"[^\n]*\n", donor.text(name), re.M)
        if found:
            report.append(f"{name}.{member}")
            base.texts[name] += "\n" + found[0]
            for other in set(re.findall(r"L((?:[A-Z]\w+)/[\w/$]+);", found[0])):
                take_class(base, donor, other, report)
            take_members(base, donor, found[0], report)


def complete(base, others, used):
    """Teaches the engine the codes that it doesn't know. Returns those that nobody knows."""
    unknown, report = [], []
    merged = ".class public LMerged;\n.super Ljava/lang/Object;\n"
    for what, codes in used.items():
        file, field = FACTORY[what]
        cases = []
        # Engines about as old as this one fit best; then those that know most of what is missing
        others.sort(key=lambda e: (abs(e.build - base.build) > 5, -sum(1 for c in codes if not base.class_for(what, c) and e.class_for(what, c) not in (None, "the extension"))))
        for code in sorted(codes):
            if base.class_for(what, code):
                continue
            for donor in others:
                name = donor.class_for(what, code)
                if name and name != "the extension":
                    take_class(base, donor, name, report)
                    donor.needed = True
                    cases.append((code, name))
                    break
            else:
                unknown.append((what, code))
        merged += f"\n.method public static {what}(I)L{file};\n    .locals 1\n"
        for code, name in cases:
            merged += (f"    const v0, {code:#x}\n    if-ne p0, v0, :not_{code & 0xffffffff:x}\n    new-instance v0, L{name};\n"
                       f"    invoke-direct {{v0}}, L{name};-><init>()V\n    return-object v0\n    :not_{code & 0xffffffff:x}\n")
        merged += "    const/4 v0, 0x0\n    return-object v0\n.end method\n"
        start = base.text(file).index(".method public static create(")
        place = re.compile(r"^    if-eqz (v\d+), :\w+\n(?:\s*\.line \d+\n|\s*\n|\s*\.local[^\n]*\n)*\s*iput (v\d+), \1, L[\w/]+;->" + field + ":I", re.M).search(base.text(file), start)
        if not place:
            stop(f"this engine looks different than expected ({file})")
        base.texts[file] = (base.text(file)[:place.start()] + f"    if-nez {place[1]}, :known\n    invoke-static {{{place[2]}}}, LMerged;->{what}(I)L{file};\n"
                            f"    move-result-object {place[1]}\n    :known\n" + base.text(file)[place.start():])
    base.texts["Merged"] = merged
    return unknown, report


def without_store(engine):
    """Without Google's store, the engine doesn't connect to it, but still disconnects at the end of
    a page, and Android then ends the game. So this makes it forget the connection it didn't get."""
    name = "Extensions/InAppControl"
    if engine.text(name) is None:
        return
    start = engine.text(name).index(".method public startSetup(")
    place = re.compile(r"^    :cond_\w+\n(?:\s*\.line \d+\n)?(?=\s*if-eqz p1, )", re.M).search(engine.text(name), start, engine.text(name).index(".end method", start))
    if not place:
        stop("this engine looks different than expected (InAppControl)")
    engine.texts[name] = (engine.text(name)[:place.end()] + f"    const/4 v1, 0x0\n    iput-object v1, p0, L{name};->serviceConn:Landroid/content/ServiceConnection;\n"
                          + engine.text(name)[place.end():])


# ── the finished app ─────────────────────────────────────────────────────────

def sign(files):
    """The signature that Android wants, with a key made just for this"""
    def digest(b):
        return base64.b64encode(hashlib.sha1(b).digest()).decode()

    def section(name, value):
        line = f"Name: {name}"
        lines, line = [line[:70]], line[70:]
        while line:
            lines.append(" " + line[:69])
            line = line[69:]
        return "\r\n".join(lines) + f"\r\nSHA1-Digest: {value}\r\n\r\n"

    head = "Manifest-Version: 1.0\r\nCreated-By: ipa2apk\r\n\r\n"
    sections = {name: section(name, digest(body)) for name, body in files.items()}
    manifest = (head + "".join(sections.values())).encode()
    signature = (f"Signature-Version: 1.0\r\nCreated-By: ipa2apk\r\nSHA1-Digest-Manifest: {digest(manifest)}\r\n\r\n"
                 + "".join(section(name, digest(text.encode())) for name, text in sections.items())).encode()
    with tempfile.TemporaryDirectory() as folder:
        def path(name):
            return os.path.join(folder, name)

        def openssl(*options):
            subprocess.run(["openssl", *options], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

        with open(path("CERT.SF"), "wb") as f:
            f.write(signature)
        with open(path("openssl.cnf"), "w") as f:
            f.write("[req]\ndistinguished_name=dn\nprompt=no\n[dn]\nCN=ipa2apk\n")
        openssl("req", "-config", path("openssl.cnf"), "-x509", "-newkey", "rsa:2048", "-nodes", "-sha256", "-days", "10000",
                "-keyout", path("key"), "-out", path("cert"))
        openssl("smime", "-sign", "-binary", "-noattr", "-md", "sha1", "-in", path("CERT.SF"), "-signer", path("cert"),
                "-inkey", path("key"), "-outform", "DER", "-out", path("CERT.RSA"))
        with open(path("CERT.RSA"), "rb") as f:
            block = f.read()
    return {"META-INF/MANIFEST.MF": manifest, "META-INF/CERT.SF": signature, "META-INF/CERT.RSA": block}


def apktool(*options):
    done = subprocess.run(["apktool", *options], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if done.returncode:
        stop("apktool failed:\n" + done.stdout[-3000:])


def main():
    options = sys.argv[1:]
    portrait = "--portrait" in options
    options = [o for o in options if o != "--portrait"]
    if len(options) < 3:
        raise SystemExit(__doc__)
    ipa, out, *engines = options
    with zipfile.ZipFile(ipa) as z:
        names = [n for n in z.namelist() if re.fullmatch(r"Payload/[^/]+\.app/Application\.cci", n)]
        if not names:
            stop("there is no game made with Multimedia Fusion in " + ipa)
        original = z.read(names[0])
    data, sounds, used = convert_data(original)
    # For trying things out: folders made by apktool before
    ready = os.environ.get("IPA2APK_ENGINES")
    with tempfile.TemporaryDirectory(dir=os.environ.get("IPA2APK_TEMP")) as work:
        folders = []
        for n, apk in enumerate(engines):
            folder = os.path.join(work, str(n))
            there = ready and os.path.join(ready, os.path.basename(apk)[:-4])
            if there and os.path.isdir(there):
                if n == 0:
                    shutil.copytree(there, folder)
                else:
                    folder = there
            else:
                print("Unpacking", os.path.basename(apk))
                apktool("d", "-q", "-p", os.path.join(work, "framework"), "-o", folder, apk)
            folders.append(folder)
        base, *others = map(Engine, folders)
        unknown, report = complete(base, others, used)
        without_store(base)
        actions = {code for what, code in unknown if what == "action"}
        if len(actions) != len(unknown):
            print("Note: no engine knows these parts of the game:", *[f"{w} {c}" for w, c in unknown if w != "action"], file=sys.stderr)
        if actions:
            print("Leaving out these actions, which no engine knows:", *sorted(actions), file=sys.stderr)
            data, sounds, _ = convert_data(original, actions)
        not_needed = [os.path.basename(apk) for apk, folder in zip(engines[1:], folders[1:]) if not any(getattr(e, "needed", False) for e in others if e.folder == folder)]
        if not_needed:
            print("Not needed for this game:", ", ".join(not_needed))
        print("Added to the engine:", ", ".join(report) or "nothing")
        for name, text in base.texts.items():
            if text is not None:
                os.makedirs(os.path.dirname(base.path(name)), exist_ok=True)
                with open(base.path(name), "w") as f:
                    f.write(text)
        raw = os.path.join(folders[0], "res", "raw")
        for name in os.listdir(raw):
            if re.fullmatch(r"s\d+\.\w+", name):
                os.remove(os.path.join(raw, name))
        # The list of numbers for the engine's own resources; apktool makes new ones without it
        for name in ("public.xml",):
            file = os.path.join(folders[0], "res", "values", name)
            if os.path.exists(file):
                with open(file) as f:
                    text = re.sub(r'\n[^\n]*type="raw" name="s\d+"[^\n]*', "", f.read())
                with open(file, "w") as f:
                    f.write(text)
        for number, wav in sounds.items():
            with open(os.path.join(raw, f"s{number:04d}.wav"), "wb") as f:
                f.write(wav)
        with open(os.path.join(raw, "application.ccn"), "wb") as f:
            f.write(data)
        manifest = os.path.join(folders[0], "AndroidManifest.xml")
        with open(manifest) as f:
            text = re.sub(r'android:screenOrientation="\w+"', f'android:screenOrientation="{"portrait" if portrait else "landscape"}"', f.read())
        with open(manifest, "w") as f:
            f.write(text)
        built = os.path.join(work, "built.apk")
        apktool("b", "-q", "-p", os.path.join(work, "framework"), "-o", built, folders[0])
        with zipfile.ZipFile(built) as z:
            files = {i.filename: z.read(i) for i in z.infolist() if not i.filename.startswith("META-INF/") and not i.is_dir()}
    with zipfile.ZipFile(out + ".part", "w") as z:
        for name, body in {**sign(files), **files}.items():
            info = zipfile.ZipInfo(name, (2014, 1, 1, 0, 0, 0))
            # Android reads these straight from the package, so they must not be compressed
            info.compress_type = zipfile.ZIP_STORED if name.startswith("res/raw/") or name == "resources.arsc" else zipfile.ZIP_DEFLATED
            z.writestr(info, body)
    os.replace(out + ".part", out)


main()
