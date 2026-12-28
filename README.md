# BrCl

Control your real browser from the command line.  
BrCl uses a small local bridge and a Chrome extension, so it can work with the browser profile you're already using without playwright, CDP, or anything as such.

## Installation

Should work on Python 3.10+ and Chrome 135+.

```powershell
git clone https://github.com/debxylen/brcl
cd brcl
pip install .
```

Load the extension:

1. Open `chrome://extensions`.
2. Turn on **Developer mode**.
3. Click **Load unpacked** and select the `extension/` folder.
4. Go to the extension's details and enable **Allow User Scripts**.

## Usage

```pwsh
brcli start
brcli list
brcli open https://example.com
brcli navigate 123456789 https://github.com/debxylen/brcl
brcli execute 123456789 "document.querySelector('[data-testid=star-button]:not([aria-label^=Unstar])')?.click(); ':)'"
brcli screenshot 123456789
brcli stop
```

<small>(browser commands also start the bridge daemon automatically if it isn't running already.)</small>

Run `brcli --help` or `brcli <command> --help` for the full command list and arguments.

## Macros

Macros are source templates for `brcli execute`, primarily for the sake of shorter, less repetitive code.

```js
// brcl:name wait_for
// brcl:signature wait_for(condition, timeoutMs?)
// brcl:description Poll until the condition returns truthy.

(async () => {
    const [condition, timeoutMs = 5000] = [ARG_RAW];
    const start = Date.now();

    while (Date.now() - start < timeoutMs) {
        const result = condition();
        if (result) return result;
        await new Promise(resolve => setTimeout(resolve, 50));
    }

    return "Condition not met before timeout";
})()
```

Register and call it:

```powershell
brcli macro register wait_for.js
brcli macro list
brcli execute 123456789 "macro::wait_for(() => document.querySelector('main'), 5000)"
```

All those three `brcl:` header lines shown above are necessary for registration.

In the template body, `ARG_RAW` gets replaced with the arguments inside `macro::name(...)`. The macros are just literal source-replacements, not function bodies or modules that BrCl calls.

---
