# Docker 部署（Linux x86-64）

在可信的单用户主机使用 Docker Engine 28 及以上版本和 Compose v2 或更新版本。从干净检出目录执行以下命令，首次使用请确认卷名未被占用。默认不挂载任何用户目录。

```sh
docker compose build
docker volume create opendirector-workspace
docker compose up -d --no-build --wait
docker compose logs --tail 40
```

用 Chrome 或 Edge 打开 http://127.0.0.1:18080 。远程主机通过 `ssh -N -L 18080:127.0.0.1:18080 user@host` 转发端口。合成 MP4 期间保持浏览器打开。服务仅供本机使用，禁止对外开放或接入不可信容器。端口冲突时设置 OPENDIRECTOR_PORT。

工程和私有设置由 UID 10001 写入独立卷 /data。启动失败时检查端口、卷属主和剩余空间。不要将卷指向原始相册。离线安装时传输 compose.yaml 和 `docker save opendirector:local -o image.tar` 的产物，使用 `docker load -i image.tar` 代替构建。

请在 Compose 服务运行时开始备份。下面的命令会先停止服务，再归档已挂载的数据。检查失败时保留原卷，如果原容器已停止，可用 `docker compose start` 重新启动。

Compose 为 /tmp 单独创建磁盘卷 scratch。为源文件、输出和并发任务预留足够的 Docker 磁盘空间。临时文件不纳入工程备份。如需清除残留文件，先结束所有任务，再在这份未改动的模板下执行 `docker compose down --volumes`。该命令删除临时卷，保留标有 external 的工程卷。首次创建工程前也应备份设置。

### 升级与恢复

以下命令在 Compose 目录执行，使用默认镜像名和卷名。自定义部署请替换为实际名称。每次使用新的备份文件名、回退镜像标签和恢复卷名，成对保存备份与对应镜像。备份包含凭据，请妥善保管并预留两份数据的空间。

```sh
set -eu
umask 077
test ! -e workspace.tar
docker volume inspect opendirector-workspace >/dev/null
if docker image inspect opendirector:before-upgrade >/dev/null 2>&1; then exit 1; fi
container=$(docker compose ps -q opendirector)
image=$(docker inspect --format '{{.Image}}' "$container")
docker compose stop
docker run --rm --network none --volumes-from "$container:ro" "$image" \
  sh -ec 'test -f /data/.opendirector/catalog.sqlite3 && tar -C /data -cf - .' > workspace.tar
tar -tf workspace.tar | grep -x './.opendirector/catalog.sqlite3'
docker image tag "$image" opendirector:before-upgrade
docker compose down
docker compose build
docker compose up -d --no-build --wait
```

重新构建前切换到目标版本的源码。回退时保留升级后的卷，从匹配的备份恢复，确认工程可以打开后再继续编辑。

```sh
set -eu
docker image inspect opendirector:before-upgrade >/dev/null
tar -tf workspace.tar | grep -x './.opendirector/catalog.sqlite3'
if docker volume inspect opendirector-restored >/dev/null 2>&1; then exit 1; fi
docker compose down
docker volume create opendirector-restored
docker run --rm -i --network none -v opendirector-restored:/data opendirector:before-upgrade tar -C /data -xf - < workspace.tar
export OPENDIRECTOR_IMAGE=opendirector:before-upgrade OPENDIRECTOR_VOLUME=opendirector-restored
docker compose up -d --no-build --wait
```

换终端前将两个导出值写入 Compose 目录的 .env。启动失败时用 `docker compose logs --tail 40` 和 `docker volume inspect opendirector-workspace` 排查。卷丢失时重新接入原卷，禁止用新空卷代替。权限不足时检查专用卷的 UID 10001 写权限。磁盘满时先清理 Docker 主机空间，再重启服务并核对上次保存的版本后重试。
