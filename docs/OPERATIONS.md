# PostgreSQL Upgrade Brief 운영 절차

## 1. 현재 운영 위치

- VM 프로젝트: `/opt/what_changes_postgresql`
- 운영 데이터: PostgreSQL, `source_snapshots`, `generated_reports` Docker volume
- 일일 수집: `what-changes-postgresql-sync.timer`
- 상태 감시: `what-changes-postgresql-health.timer`
- 내부 접속 주소: `http://10.65.50.99`
- 공개 포트: 웹 TCP 80만 `10.65.50.99`에 바인딩
- PostgreSQL 5432와 Ollama 11434: 호스트에 공개하지 않음

### 자동 수집 원본 검증

일일 수집 스크립트는 기존 원본 검증 후 신규 자료를 수집하고, 수집 직후와 파싱·분류 완료 후 다시 전수 검증한다.

```text
verify → collect → verify → parse → classify → verify
```

`verify_snapshots`는 저장 파일, DB `content_sha256`, DB `raw_html`을 서로 대조한다. 어느 단계에서든 파일 누락이나 해시 불일치가 발견되면 작업이 즉시 실패하며 이후 파싱·분류를 실행하지 않는다.

## 2. 외부 백업 저장소 준비

백업은 VM 루트 디스크와 `tmpfs`, `overlay`, `squashfs`를 기본적으로 거부한다. NFS, NAS 또는 별도 영구 디스크를 먼저 `/mnt/what-changes-backup` 등에 마운트한다.

```sh
sudo install -d -m 0750 -o rock -g rock /etc/what-changes-postgresql
sudo vi /etc/what-changes-postgresql/backup.env
```

설정 예:

```text
WHAT_CHANGES_BACKUP_ROOT=/mnt/what-changes-backup
WHAT_CHANGES_BACKUP_RETENTION_DAYS=35
WHAT_CHANGES_RELEASE_ID=<배포 커밋 또는 릴리스 ID>
```

백업 service와 timer 설치:

```sh
sudo install -m 0644 /opt/what_changes_postgresql/ops/systemd/what-changes-postgresql-backup.service /etc/systemd/system/what-changes-postgresql-backup.service && sudo install -m 0644 /opt/what_changes_postgresql/ops/systemd/what-changes-postgresql-backup.timer /etc/systemd/system/what-changes-postgresql-backup.timer && sudo systemctl daemon-reload && sudo systemctl enable --now what-changes-postgresql-backup.timer
```

첫 수동 실행과 결과 확인:

```sh
sudo systemctl start what-changes-postgresql-backup.service && sudo systemctl status --no-pager what-changes-postgresql-backup.service && sudo journalctl -u what-changes-postgresql-backup.service -n 100 --no-pager
```

## 3. 백업 내용과 검증

각 백업 디렉터리에는 다음 파일이 생성된다.

- `database.dump`: PostgreSQL custom format dump
- `source_snapshots.tar.gz`: 공식 원문 스냅샷
- `generated_reports.tar.gz`: 생성 보고서
- `metadata.txt`: 생성시각, 호스트, 배포 ID, 이미지 ID
- `SHA256SUMS`: 무결성 체크섬

운영 DB를 덮지 않고 임시 검증 DB에 복원하는 명령:

```sh
/opt/what_changes_postgresql/ops/backup/verify_restore.sh /mnt/what-changes-backup/what_changes_postgresql/<UTC_TIMESTAMP>
```

성공 시 체크섬과 tar 검증, 임시 DB 복원, 핵심 테이블 건수를 출력한 뒤 임시 DB를 제거한다.

운영 환경과 격리된 빈 Compose 프로젝트에 DB와 두 파일 볼륨을 모두 복원하고, 외부망을 끈 웹에서 기존 비교 조회까지 확인하는 드릴:

```sh
/opt/what_changes_postgresql/ops/backup/drill_full_restore.sh /mnt/what-changes-backup/what_changes_postgresql/<UTC_TIMESTAMP>
```

드릴은 운영과 다른 컨테이너·네트워크·볼륨 이름을 강제하며 성공·실패와 관계없이 드릴 자원을 제거한다. 운영 Compose 프로젝트명은 드릴 대상으로 사용할 수 없다.

## 4. 상태 감시

상태 감시는 매시간 루트 디스크와 `db`, `web` 컨테이너를 검사한다. 디스크 사용률 70% 이상 또는 컨테이너 비정상 시 service가 실패하고 journal에 `CRITICAL`을 기록한다.

```sh
systemctl list-timers what-changes-postgresql-health.timer --no-pager
sudo systemctl status --no-pager what-changes-postgresql-health.service
sudo journalctl -u what-changes-postgresql-health.service -n 100 --no-pager
```

외부 메일·Slack 알림은 아직 연결하지 않았다. systemd/journal 실패를 외부 모니터링에 연결하는 작업이 남아 있다.

## 5. 장애 확인

```sh
cd /opt/what_changes_postgresql && docker compose ps && docker compose logs --tail=100 web db
```

웹 상태 점검:

```sh
cd /opt/what_changes_postgresql && docker compose exec -T web python -c 'import urllib.request; print(urllib.request.urlopen("http://127.0.0.1:8000/health/", timeout=5).read().decode())'
```

## 6. 고객 보고서 프로필

관리자 화면의 `Report profiles`에서 고객명, 프로젝트명과 선택 로고를 등록한다. 로고는 2MB 이하 PNG/JPEG만 사용한다. 비활성 프로필은 새 비교·출력에서 선택할 수 없다.

프로필 metadata는 PostgreSQL에, 로고는 `/app/data/generated_reports/media/report_profiles/logos/`에 저장된다. 두 위치 모두 백업 세트에 포함된다.

운영 DB나 volume을 덮어쓰는 재난 복구는 이 문서의 격리 드릴과 다르다. 물리적으로 다른 VM과 실제 외부 백업 저장소 시험이 끝나기 전에는 P10을 완료 처리하지 않는다.
