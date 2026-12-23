# 第三方组件声明 / Third-Party Notices

KOEVRA 本体以 GNU GPL v3 发布（见 `LICENSE`）。运行时使用了以下兼容 GPL-3.0 的开源组件：

## capture-system-or-process-audio 1.4.2

- 用途：游戏模式「[游戏语音] 仅队友麦」——通过 Windows WASAPI Application Loopback
  （`ActivateAudioInterfaceAsync` + `AUDIOCLIENT_PROCESS_LOOPBACK`）只采集指定进程
  （`RiotClientServices.exe`，无畏契约游戏内语音）的输出音频。
- 许可证：MIT OR Apache-2.0（本项目按 MIT 使用）
- 仓库：https://github.com/s0d3s/capture-system-or-process-audio

```
MIT License

Copyright (c) 2026 SoDeS (@s0d3s) and Contributors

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
```

该包自带的依赖归属声明（其 Rust 原生扩展使用的 crate）：

| 依赖 | 版本 | 许可证 | 上游 |
| --- | --- | --- | --- |
| pyo3 / pyo3-ffi / pyo3-macros | 0.30.1 | MIT OR Apache-2.0 | https://github.com/PyO3/pyo3 |
| crossbeam-utils | 0.8.23 | MIT OR Apache-2.0 | https://github.com/crossbeam-rs/crossbeam |
| windows / windows-core | 0.62.2 | MIT | https://github.com/microsoft/windows-rs |
| libloading（Linux 用） | 0.8.9 | ISC | https://github.com/nagisa/rust_libloading |
