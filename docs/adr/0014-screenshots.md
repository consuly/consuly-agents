# 0014: Agents look at their pages with a browser in the VM

Status: accepted, 2026-12-26

## Context

Workers build web pages with `code` ([0011](0011-sandbox.md)), but could not see them. Stored files hold only text
([0012](0012-stored-files.md)), so a picture could not leave the VM or reach a model.

## Decision

**A new tool, `screenshot`.** It takes stored files, the page among them, and a size. Chromium opens the page in a new VM, and
the tool gives the picture, the console and the names of missing files. There is no command and no web address: showing sites on the
internet needs a network, and a decision of its own.

**The same VM and image as `code`.** A page is agent code, so it gets the same limits and no network. In our trial, the largest page peaked at
about 600 MB of the 1 GB, with 240 MB of other files. Chromium runs without its own sandbox, which cannot start there: the VM is the boundary.
The runner did not change. The picture leaves the VM as base64 text, and both tools share the two places.

**The app does not decode pictures.** It accepts only a PNG header with the size that was asked for, because the page could forge the answer.

**A picture is a record** like other files: never changed, tied to its tool use, with its SHA-256 in the event `image.stored`.
`GET /api/objectives/{id}/images/{call_id}` shows it.

**Only workers whose model can see get the tool.** The admin says so with `images = true` in the models file. The planner is told how many
workers that is. A worker sees its last two pictures, and other workers only get its report.

**A reviewer whose model can see gets pictures too:** the four newest of all finished attempts. In our first real run, two workers described
the same picture differently, and a reviewer without it could not tell who was right.

**Every picture has one name for all agents,** such as `picture-2ddd99d8`, from the identifier of its use. When each prompt numbered its own
pictures, a reviewer took the "Image 1" that it got for the "Image 1" of a report, and described the wrong one.

**Budget.** Providers count images differently. We reserve 2,500 tokens and one for 400 pixels, more than the rules that
Anthropic, OpenAI and Google publish. A server behind `openai-compatible` may have other rules.

**Dependencies.** Debian's `chromium-headless-shell`, and two fonts. Most of Chromium is BSD-3-Clause, but parts are LGPL, MPL or GPL, which
[0005](0005-dependencies-and-licences.md) partly refuses. As with npm ([0013](0013-packages.md)), this is an exception for this image only: the
operator builds it, and we do not publish it. The app has no new dependency.

**Limits:** 320 to 1,920 pixels wide, 320 to 3,000 high, 4 million in total, 740 KB, and 15 seconds for the page.

## Consequences

- Text in a picture can try to instruct a model, like any tool result. It never grants a permission.
- Known secrets are not removed from pictures. Agent code gets none, but a page can show what the agent wrote into it.
- Pictures go to the model's provider.
- A page that needs fonts, scripts or images from other sites looks different from how people will see it.
- The image is about 570 MB larger, for every use of `code` too.
- Chromium is only as new as the last run of `install.sh`. A flaw in it stays in the VM.
