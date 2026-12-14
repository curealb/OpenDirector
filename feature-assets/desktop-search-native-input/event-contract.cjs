const { app, BrowserWindow } = require("electron");
const fs = require("node:fs");
const { tmpdir } = require("node:os");
const { join } = require("node:path");
const scratch = fs.mkdtempSync(join(tmpdir(), "opendirector-native-input-"));
app.setPath("userData", scratch);
app
  .whenReady()
  .then(async () => {
    const w = new BrowserWindow({
      width: 500,
      height: 300,
      show: true,
      webPreferences: { backgroundThrottling: false },
    });
    await w.loadURL(
      "data:text/html," +
        encodeURIComponent(
          `<button id="toggle" style="position:absolute;left:100px;top:60px;width:160px;height:50px">Search</button><input id="search" style="position:absolute;left:100px;top:150px"><script>window.events=[];for(const type of ['pointerdown','mousedown','pointerup','mouseup','click'])document.addEventListener(type,e=>events.push({type:e.type,trusted:e.isTrusted,target:e.target.id}));toggle.onclick=()=>search.focus();</script>`,
        ),
    );
    const evaluate = (code) => w.webContents.executeJavaScript(code);
    const point = await evaluate(
      `(()=>{const r=toggle.getBoundingClientRect();return{x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height/2)}})()`,
    );
    await evaluate("toggle.click()");
    const dom = await evaluate(
      "({events:[...events],inputFocused:document.activeElement===search})",
    );
    await evaluate("events=[];search.blur()");
    w.focus();
    w.webContents.focus();
    for (const type of ["mouseMove", "mouseDown", "mouseUp"])
      w.webContents.sendInputEvent({
        type,
        ...point,
        ...(type === "mouseMove" ? {} : { button: "left", clickCount: 1 }),
      });
    let native;
    for (let i = 0; i < 100; i++) {
      native = await evaluate(
        "({events:[...events],inputFocused:document.activeElement===search})",
      );
      if (native.events.some((e) => e.type === "click")) break;
      await new Promise((resolve) => setTimeout(resolve, 10));
    }
    const satisfies = (x) =>
      ["pointerdown", "mousedown", "click"].every((type) =>
        x.events.some(
          (e) => e.type === type && e.trusted && e.target === "toggle",
        ),
      );
    const result = {
      electronVersion: process.versions.electron,
      platform: process.platform,
      dom,
      native,
      domSatisfiesUserInput: satisfies(dom),
      nativeSatisfiesUserInput: satisfies(native),
      nativeWindowFocused: w.isFocused(),
      webFocused: w.webContents.isFocused(),
    };
    if (process.env.NATIVE_INPUT_RECEIPT)
      fs.writeFileSync(
        process.env.NATIVE_INPUT_RECEIPT,
        JSON.stringify(result, null, 2) + "\n",
      );
    console.log(JSON.stringify(result));
    if (satisfies(dom) || !satisfies(native))
      throw new Error("Native input contract comparison failed");
    w.destroy();
    app.exit(0);
  })
  .catch((e) => {
    console.error(e);
    app.exit(1);
  });
