# PCAPdroid 观察台修正版

发行页上的 `PCAPdroid_v2.0.5-observer.1.apk` 采用独立包名 `org.arkobserver.pcapdroid`，可与上游版共存。配套观察台启动新录制时优先选择修正版，查询状态及停止录制时沿用启动该次录制的采集器。

转发库达到套接字上限后，优先回收尚未成功回送过数据的 UDP 映射，再按最近活动时间排序。旧映射回收后，迟到的 UDP 回应可能无法送回游戏。转发的套接字上限、空闲超时和端口范围沿用上游设置。

## 构建

基线为 PCAPdroid v2.0.5（`692fd337bd6b622f5fdc5e042dcb14d95faa59b6`），其中 zdtun 为 `4a53fbbbfc16ed012af676a871dd989f3583a5e6`。使用 JDK 17 或 21、Android SDK Platform 37.0、NDK 28.2.13676358 和 CMake 3.22.1。从观察台仓库根目录执行以下命令。

```sh
patches="$(pwd)/android/pcapdroid"
git clone --branch v2.0.5 --recurse-submodules https://github.com/emanuele-f/PCAPdroid.git
cd PCAPdroid
git apply "$patches/observer-build.patch"
git -C submodules/zdtun apply "$patches/zdtun.patch"
./gradlew assembleStandardRelease
```

使用标准版构建以包含上游 ushark 组件。输出位于 `app/build/outputs/apk/standard/release/`。分发前使用自己的发布密钥和 Android Build Tools 的 `apksigner` 签名。发布附件中的对应源码包保留了固定子模块的文件；从源码包直接构建时使用 `./gradlew assembleStandardRelease -x :app:checkSubmodules`，该归档不包含 Git 元数据。

在 Linux 上可从已应用补丁的 `PCAPdroid/submodules/zdtun` 目录运行回归测试。测试向 255 个本机回环目标各发一个 UDP 数据报，检查每个都已送达，并验证原有 TCP 连接仍能双向收发。

```sh
cc -D_LITTLE_ENDIAN -I. "$patches/test_udp_pressure.c" tests/test_utils.c zdtun.c utils.c \
  -Wl,--wrap=connect,--wrap=socket -o /tmp/test_udp_pressure
/tmp/test_udp_pressure
```
