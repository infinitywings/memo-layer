# Third-party notices

rka-memory is under the [MIT License](LICENSE). Two experiment scripts copy
prompts from other projects, both under the MIT License too. Neither script is
part of the installed package.

| Copied text | In | From |
|---|---|---|
| The self-reflection prompt for programming tasks | `scripts/e9_bench.py`, `REFLEXION` | [Reflexion](https://github.com/noahshinn/reflexion), `programming_runs/generators/py_generate.py` at commit 49485efc8fa2514dd98edfb8427ed27ad06fb391 |
| The judges' prompts | `scripts/e3_bench.py`, `judge_prompt` and `priming_judge` | [ImplicitMemBench](https://github.com/qinchonghanzuibang/ImplicitMemBench), `src/evaluation/evaluation.py` at commit 927413bf3f5389bb47c94c2a0ba987e435b101b8 |

The data of ImplicitMemBench is under CC BY 4.0. It is not in this repository:
`scripts/e3_bench.py fetch` downloads it. `scripts/e11_bench.py` reads a prompt of
[Dynamic Cheatsheet](https://github.com/suzgunmirac/dynamic-cheatsheet) (MIT
License) from a clone, and holds only the heading its authors put over the sheet.

## Reflexion

Copyright (c) 2023 Noah Shinn

## ImplicitMemBench

Copyright (c) 2026 Chonghan Qin

## The MIT License, which both are under

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
