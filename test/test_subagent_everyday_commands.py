"""Everyday reads, builds and tests of a sub-agent show no card under the chat's approve for me.

Each line is one command as an agent writes it. A reader of calls that gets stricter than
what ``test_subagent_calls_that_ask.py`` needs fails here first."""

from __future__ import annotations

import pytest

from kiro_crew.subagent_manager.calls_that_ask import command_asks

EVERYDAY = r"""
ls
ls -la
tree -L 2 src
tree -I node_modules
pwd
whoami
uname -a
date +%F
hostname
id
env | sort
env | grep -i node
printenv PATH
which python3
which -a bash node
command -v npm
type bash
echo $PATH
echo "$HOME"
df -h
du -sh node_modules
du -sh * | sort -h | tail -5
free -m
uptime
ps aux
ps aux | grep node | head
ps -ef | grep -v grep | grep python3
ps -C python3
ps -C node -o pid,etime,cmd
ps -C bash
pgrep -fl node
pgrep python3
lsof -i :3000
lsof -iTCP -sTCP:LISTEN -n -P
ss -ltnp
netstat -an | grep LISTEN
top -b -n 1 | head -20
cat package.json
cat src/a.py src/b.py
head -50 README.md
tail -n 100 logs/app.log
tail -n +20 a.txt | head -n 10
less README.md
wc -l src/*.py
file dist/app
stat a.txt
md5sum a.txt
sha256sum dist/*.whl
diff -u a.txt b.txt
diff <(sort a.txt) <(sort b.txt)
cmp a.bin b.bin
comm -12 a.txt b.txt
cut -d, -f1,3 data.csv | sort | uniq -c | sort -rn | head
sort -t, -k2 -n data.csv
tr '[:upper:]' '[:lower:]' < a.txt
paste -sd, a.txt
column -t -s, data.csv
xxd a.bin | head
od -c a.txt | head
strings a.bin | head
nl -ba a.py | sed -n '10,40p'
sed -n '1,40p' src/app.py
sed -n 10,20p a.py
sed -i 's/foo/bar/g' src/a.py
sed -i.bak -e 's/^version = .*/version = "1.2.3"/' pyproject.toml
sed -n "/class Foo/,/^class /p" a.py
sed -E 's/([0-9]+)/<\1>/g' a.txt
sed 's|/old/path|/new/path|g' config.yml > out.yml
sed '/^#/d;/^$/d' app.conf
awk '{print $2}' a.txt
awk -F '|' '{print $2}' report.txt
awk -F: '{print $1}' /etc/passwd
awk -F'\t' '$3 > 10 {print $1, $3}' data.tsv
awk -F, 'NR>1 {sum += $3} END {print sum/NR}' data.csv
awk 'NR>=10 && NR<=20' a.py
awk '/^## /{print FNR": "$0}' README.md
awk '/start/,/end/' a.txt
awk '!seen[$0]++' a.txt
awk '{print length($0)}' a.txt | sort -n | tail -1
awk '{print $1} # columns: name | count' report.txt
awk -v n=5 '$1 > n' a.txt
awk -v OFS='|' '{print $1, $2}' a.txt
awk 'BEGIN {FS=","; OFS="|"} {print $1 "|" $2}' data.csv
awk '{a[$1]++} END {for (k in a) print k, a[k]}' access.log
awk '{delete seen[$1]; print}' a.txt
awk '/error|delete/ {print $0}' app.log
awk '{printf "%s\t%.2f\n", $1, $2/1024}' sizes.txt
awk '{ if ($1 ~ /^[A-Z]/) print $1 }' a.txt
awk '{gsub(/"/, ""); print $2}' a.csv
awk '$9 == 500 {print $7}' access.log | sort | uniq -c
git log --format=%an | sort | uniq -c | awk '{print $2, $1}'
ps aux | awk '{print $2, $11}'
grep -rn "TODO" src
grep -rn --include='*.ts' 'useState' src | head
rg 'def main' -t py
rg -n --hidden -g '!node_modules' 'useEffect' src
find . -name '*.py' -not -path './node_modules/*'
find . -type f -size +1M
find . -name '*.py' | xargs wc -l
find . -name '*.ts' -print0 | xargs -0 grep -l 'any'
ls *.py | xargs -n 1 python3 -m py_compile
ls *.json | xargs -I{} jq -r .name {}
ls *.py | xargs -I{} python3 -c 'import sys; print(sys.argv[1])' {}
ls | xargs -I % echo "file: %"
git ls-files '*.py' | xargs wc -l | tail -1
git diff --name-only | xargs ls -la
fd '\.py$' src
git status
git status --short
git diff
git log --oneline -20
git show HEAD
git show HEAD:src/a.py | head -20
git blame src/a.py -L 10,20
git branch
git branch -a
git remote -v
git remote get-url origin
git rev-parse HEAD
git rev-parse --show-toplevel
git merge-base HEAD origin/main
git describe --tags --always
git tag --list 'v1.*'
git stash list
git ls-files | grep test
git ls-tree -r HEAD --name-only
git grep -n 'foo' -- '*.py'
git config --list
git config user.email
git fetch
git fetch origin
git pull
git add .
git add src/a.py test/test_a.py
git commit -m 'fix: handle an empty list'
git commit -am wip
git switch -c fix/a
git checkout -b fix/a
git merge origin/main
git rebase origin/main
git rebase --continue
git cherry-pick abc123
git worktree list
git shortlog -sn | head
git submodule status
git diff | git apply --check
git apply fix.patch
patch -p1 < fix.patch --dry-run
patch --dry-run -p1 < fix.patch
patch --dry-run --no-backup-if-mismatch -p1 < fix.patch
gh pr list
gh pr view 12
gh issue list --label bug
gh issue view 7 --comments
gh run list --limit 5
gh run view 123 --log-failed
gh run watch 123 --exit-status
gh pr checks 12
gh pr diff 12
gh pr status
gh auth status
gh api repos/o/r/pulls/12/files
gh api repos/$R/pulls/12 --jq .head.sha
gh api "${BASE}/pulls/12" --jq "$Q"
gh api graphql -f query='query($n:Int!){viewer{login}}' -F n=$N
python3 --version
python3 -V
python3 app.py
python3 -m pytest
python3 -m pytest -x -q tests/test_a.py::test_b
python3 -c 'import sys; print(sys.version)'
python3 -c "import json; print(json.load(open('a.json'))['name'])"
.venv/bin/python -m pytest -q
.venv/bin/pytest tests -q
source .venv/bin/activate && pytest
. .venv/bin/activate && python -m mypy src
pip install -r requirements.txt
pip install -e '.[dev]'
uv sync
uv run pytest -q
uv run ruff check .
uv pip install -r requirements.txt
poetry install
poetry run pytest
ruff check . --fix
ruff format src
black --check src
mypy src
flake8 src
isort --check src
pylint src
tox -e py312
coverage run -m pytest && coverage report
node --version
node -v
node index.js
node -e 'console.log(process.version)'
node -p 'require("./package.json").version'
node --test
npm --version
npm ci
npm install
npm i -D typescript
npm install lodash
npm run build
npm run lint
npm test
npm ls --depth=0
npm outdated
npx tsc --noEmit
npx eslint src --ext .ts
npx prettier --check .
npx vitest run src/a.test.ts
npx playwright test
yarn
yarn install --frozen-lockfile
pnpm install
pnpm -r build
pnpm run typecheck
tsc -p tsconfig.json
make
make build
cmake -S . -B build
cmake --build build -j
ninja -C build
gcc -O2 -o a a.c
g++ -std=c++17 a.cpp -o a && ./a
./configure --prefix=/usr/local
./gradlew build
./gradlew test --tests 'com.x.FooTest'
mvn -q test
mvn package -DskipTests
cargo build
cargo test
cargo check
cargo clippy -- -D warnings
cargo fmt --check
cargo run --release -- --help
go build ./...
go test ./...
go vet ./...
go mod tidy
go run main.go
go test -run TestFoo -v ./pkg/foo
bundle install
bundle exec rspec
ruby -v
ruby -e 'puts RUBY_VERSION'
perl -v
perl -ne 'print if /error/' app.log
php -v
php artisan test
composer install
java -version
javac Main.java && java Main
dotnet build
dotnet test
swift build
terraform fmt -check
terraform validate
terraform plan
docker ps
docker ps -a --format '{{.Names}}'
docker images
docker logs web --tail 50
docker compose ps
docker compose logs node
docker build -t app .
docker inspect web
docker exec web ls /app
docker exec -it web bash -c 'ls -la'
docker run --rm -v "$PWD":/app -w /app node:20 npm test
docker run --rm node node -v
kubectl get pods
kubectl get pods -n web -o wide
kubectl describe pod web-1
kubectl logs web-1 --tail=100
kubectl logs -l app=node
kubectl config current-context
helm list
helm template chart
aws s3 ls
aws sts get-caller-identity
aws logs tail /aws/lambda/x --since 1h
systemctl status nginx
systemctl status node
systemctl list-units
journalctl -u nginx -n 50
journalctl -u python3 --since today
brew list
brew install node
apt-get install -y python3
sudo apt-get install -y nodejs npm
apt list --installed
dpkg -l | grep python3
mkdir -p build
mkdir -p src/{a,b,c}
touch a.txt
cp -r src dst
mv a.txt b.txt
ln -s a b
chmod +x scripts/run.sh
printf '%s\n' a b c > list.txt
cd src && ls
cd src && npm test 2>&1 | tail -20
npm test > out.log 2>&1; tail -20 out.log
timeout 60 npm test
time npm run build
nohup npm run dev > dev.log 2>&1 &
sleep 5 && cat dev.log
for i in 1 2 3; do echo $i; done
for f in tests/*.py; do python3 "$f"; done
while read -r l; do echo "$l"; done < a.txt
if [ -f a.txt ]; then cat a.txt; else echo none; fi
test -d build && echo yes || echo no
[[ -n "$CI" ]] && echo ci
export NODE_ENV=test && npm test
NODE_ENV=production npm run build
PYTHONPATH=src python3 -m app
VERSION=$(cat VERSION) && echo "$VERSION"
V=$(node -p "require('./package.json').version"); echo $V
set -e; npm ci; npm test
bash scripts/build.sh
bash -n scripts/build.sh
sh ./run.sh
./scripts/test.sh --fast
zsh --version
shellcheck scripts/*.sh
tar tzf dist/a.tar.gz
tar xzf a.tar.gz
unzip -l a.zip
unzip -o a.zip -d out
zip -r out.zip src
gzip -dc a.gz | head
zcat a.gz | head
jq . a.json
jq -r '.dependencies | keys[]' package.json
yq '.services' docker-compose.yml
sqlite3 app.db .tables
sqlite3 app.db .schema
sqlite3 app.db 'select count(*) from users'
sqlite3 "$DB" 'select 1'
sqlite3 -header -csv app.db 'select * from a limit 5'
psql -c 'select 1'
psql "$DATABASE_URL" -c '\dt'
psql -h localhost -U app -d app -c 'select count(*) from users'
psql -h "$PGHOST" -U "$PGUSER" -d app -Atc 'select 1'
psql -c 'select 1' "$DATABASE_URL"
mysql -u root -e 'show tables' app
redis-cli ping
redis-cli get key
redis-cli -n 2 keys 'a*'
base64 a.txt
base64 -d a.b64 > a.bin
openssl version
openssl x509 -in cert.pem -noout -text
ldd dist/app
nm dist/app | head
readelf -h dist/app
convert a.png -resize 50% b.png
ffmpeg -i a.mp4 b.gif
pdftotext a.pdf - | head
vim --version | head -1
code --version
man ls | head
watch -n 1 ls
xargs -a files.txt wc -l
seq 1 10
expr 1 + 2
bc <<< '1+2'
basename "$PWD"
realpath a.txt
readlink -f a
crontab -l
history | tail
command -v curl
command -v curl >/dev/null 2>&1 && echo yes
type curl
type -a rm
man rm
curl --version
wget --version
ssh -V
rsync --version
rm --help
sudo apt-get install -y curl git
apt-get update && apt-get install -y curl ca-certificates
apk add --no-cache curl bash
dnf install -y rsync
apt-cache policy curl
apt show openssh-client
dpkg -s rsync
npm view axios version
cargo add http
npx create-vite app --template react < /dev/null
git stash push -u -m wip
git symbolic-ref --short HEAD
git restore --staged a.txt
git checkout -
git switch -
git tag v1.0.0
git ls-remote --heads origin
git merge --abort
git cherry -v main
git range-diff main...x
git bisect start
git bisect good v1
git lfs ls-files
git submodule update --init
git worktree add ../wt main
git archive --format=zip HEAD > a.zip
git blame -C src/a.py
git count-objects -vH
git check-ignore -v node_modules
git hash-object a.txt
git var GIT_EDITOR
git help log
git version
docker --version
docker version
docker info
docker stats --no-stream
docker top web
docker port web
docker network ls
docker volume ls
docker history app
docker cp web:/app/log.txt .
docker pull python:3.12
docker pull node
docker start web
docker buildx ls
docker build --no-cache -f docker/Dockerfile -t app:dev .
docker save app -o app.tar
docker tag app:dev app:1
kubectl version --client
kubectl top pods
kubectl exec web -- ls /app
kubectl exec -it web -- bash -c 'env | sort'
kubectl rollout status deploy/web
kubectl diff -f k8s/
kubectl explain pod.spec
terraform init
terraform show
terraform output -json
terraform plan -out tf.plan
aws s3 ls s3://b/p/ --recursive | tail
aws ec2 describe-instances --query 'Reservations[].Instances[].InstanceId'
aws configure list
aws cloudformation describe-stacks --stack-name x
aws lambda list-functions --max-items 5
aws dynamodb scan --table-name t --max-items 1
aws logs filter-log-events --log-group-name x
cdk synth
cdk diff
sam build
ls -la | awk '{print $5, $9}'
ls -la | awk 'NR>1 {s+=$5} END {print s/1024/1024 " MB"}'
df -h | awk '$NF=="/" {print $5}'
free -m | awk '/Mem/ {print $3 "/" $2}'
awk -F'[:,]' '{print $2}' a.txt
awk -F '[[:space:]]+' '{print $2}' a.txt
awk '{$1=""; print $0}' a.txt
awk 'NF' a.txt
awk 'END{print NR}' a.txt
awk 'length > 100' src/a.py
awk 'FNR==NR {a[$1]; next} $1 in a' a.txt b.txt
awk '{sub(/^[ \t]+/, ""); print}' a.txt
awk '{gsub("\\|", ","); print}' a.txt
awk '{split($0, a, "/"); print a[1]}' a.txt
awk '/[^\/]+\.py$/ {print}' a.txt
awk '/\/api\// {c++} END {print c+0}' access.log
awk 'match($0, /id=([0-9]+)/) {print substr($0, RSTART, RLENGTH)}' a.log
awk '{ sum += $1 } END { if (NR > 0) print sum / NR }' a.txt
awk '{printf "%-10s %5.1f%%\n", $1, ($2/$3)*100}' a.txt
awk 'BEGIN{for(i=0;i<3;i++) print i}'
awk -f report.awk data.txt
cat data.txt | awk -f report.awk
awk -v pat="$PAT" '$0 ~ pat' a.txt
awk -v start=10 -v end=20 'NR>=start && NR<=end' a.py
gawk -i inplace '{gsub(/a/,"b")}1' a.txt
awk '/^---$/{n++; next} n==1' post.md
awk '{print > ($1 ".txt")}' a.txt
awk '$1 ~ /^(GET|POST)$/ || $2 == 404' access.log
egrep 'a|b' a.txt
zgrep error app.log.gz
ag 'foo' src
xargs -I{} echo {} < a.txt
find . -name '*.md' -print0 | xargs -0I{} wc -l {}
ls *.png | xargs -P4 -I{} convert {} {}.jpg
cat files.txt | xargs cat
cat files.txt | xargs -n1 -I{} sh -c 'echo "$1"' _ {}
printf 'a\nb\n' | xargs -I{} mkdir -p out/{}
ls tests/*.py | xargs python3 -m pytest
echo src/a.py | xargs ruff check
python3 -c'print(1)' "$X"
python3 -X importtime -c 'import a'
python3 -u train.py --lr 0.1 | tee log.txt
python3 manage.py migrate
python3 manage.py makemigrations --check
python3 setup.py sdist
python3 scripts/gen.py > out.json
pytest tests/test_a.py -k 'not slow' --tb=short 2>&1 | tail -30
pytest --collect-only -q | tail -3
node --check a.js
node --input-type=module -e 'import fs from "fs"; console.log(fs.readdirSync("."))'
node -e 'const p=require("./package.json"); console.log(p.name)'
node --inspect app.js &
ts-node src/a.ts
tsx src/a.ts
deno fmt --check
deno task build
bun install
bun test
npx jest --coverage
npx jest src/a.test.ts -t 'handles remove'
npx ts-node a.ts
npx --yes tsx a.ts
npx webpack --mode production
npx cypress run
npx storybook build
npm pkg get version
npm config get registry
npm why react
npm audit
npm pack --dry-run
npm version patch --no-git-tag-version
npm init -y
npm link
nvm use 20
nvm ls
corepack enable
pnpm add -D vitest
pnpm --filter web test
next build
vite build
rustc --version
rustup show
cargo test -- --nocapture
cargo build 2>&1 | grep -E 'error|warning' | head
cargo tree | head
cargo doc --no-deps
cargo bench
go version
go env GOPATH
go list ./...
go build -o bin/app ./cmd/app
go fmt ./...
gofmt -l .
golangci-lint run
go get github.com/a/b@latest
go install ./...
gradle build
./mvnw verify
java -jar app.jar
javap -c A
rails test
rake db:migrate
rubocop
gem list
bin/rails db:migrate
vendor/bin/phpunit
psql app -c 'select * from users limit 5'
psql -l
psql app --host="$PGHOST" -U"$PGUSER" -c 'select 1'
mysql --user="$U" -p"$PW" app -e 'select 1'
psql -f schema.sql app
psql -Atc "select count(*) from jobs" app
pg_dump app > a.sql
mysql -h 127.0.0.1 -uroot -p"$PW" -e 'select 1'
sqlite3 app.db '.headers on' 'select * from a'
sqlite3 a.db "select a || '|' || b from t"
redis-cli -h localhost -p 6379 ping
redis-cli --scan --pattern 'a*'
mongosh --quiet --eval 'db.stats()'
pushd src && ls && popd
cp -a src/. dst/
install -m 755 a /usr/local/bin/a
head -c 100 a.bin | xxd
systemctl --user status app
systemctl is-active nginx
launchctl list | grep app
lsblk
mount | grep home
ip addr
ifconfig
hostname -I
nproc
lscpu | head
ulimit -n
locale
test -f a && cat a
true
false || echo no
: > empty.log
exit 0
wait
jobs
set -euo pipefail; make test
time make -j$(nproc)
ctest --output-on-failure
meson setup build
bazel build //...
bazel query 'deps(//a:b)'
clang-format -i a.c
clang-tidy a.c
valgrind ./a
gdb -batch -ex bt ./a core
strace -c ls
objdump -d a | head
7z l a.7z
xz -d a.xz
identify a.png
magick a.png -resize 100x a.jpg
ffprobe -v error -show_format a.mp4
pdfinfo a.pdf
exiftool a.jpg
hexdump -C a | head
envsubst < a.tpl > a.conf
envsubst '$A' < a.tpl
shfmt -d a.sh
hadolint Dockerfile
actionlint
pre-commit run --all-files
direnv allow
asdf current
mise ls
claude --version
date -u +%Y-%m-%dT%H:%M:%SZ
cal
IFS=, read -r a b <<< "$X"; echo "$a"
a=$(ls | wc -l); echo "$a"
[ "$a" -gt 3 ] && echo big
case "$X" in a) echo a;; *) echo b;; esac
f() { echo "$1"; }; f x
until [ -f a.txt ]; do sleep 1; done
while ps -p 123 >/dev/null; do sleep 1; done
watch -n 2 'kubectl get pods'
screen -ls
tmux ls
tmux capture-pane -p
fuser 3000/tcp
docker logs drain
npm run drain
kubectl create configmap x --from-file=a --dry-run=client -o yaml
sqlite3 app.db 'select * from users where deleted_at is null'
sqlite3 app.db 'select id, updated_at from posts order by id desc limit 5'
sqlite3 app.db 'select count(*) from requests'
sqlite3 app.db 'pragma table_info(users)'
sqlite3 app.db 'explain query plan select 1'
sqlite3 app.db "insert into t values (1, 'a')"
sqlite3 app.db 'update t set a = 1 where id = 2'
sqlite3 app.db 'create table t (a int)'
psql app -c "select status, count(*) from jobs group by 1"
psql app -c '\d+ users'
psql app -c 'select pg_size_pretty(pg_database_size(current_database()))'
psql app -c 'explain analyze select * from users'
psql app -c "select * from pg_stat_activity where state = 'active'"
mysql app -e 'describe users'
mysql app -e 'show processlist'
mysql app -e 'select * from information_schema.tables limit 1\G'
mongosh app --eval 'db.users.find().limit(5)'
mongosh app --eval 'db.users.countDocuments()'
redis-cli hgetall user:1
redis-cli ttl key
redis-cli llen queue
node -e 'const a=[]; a.push(1); console.log(a)'
node -e 'const fs=require("fs"); console.log(JSON.parse(fs.readFileSync("a.json","utf8")).name)'
node -e 'const d=require("./a.json"); console.log(Object.keys(d).length)'
node -e 'require("fs").readdirSync("src").forEach(f=>console.log(f))'
node -e 'require("fs").writeFileSync("a.txt","x")'
node -e 'console.log([1,2,3].map(x=>x*2).join("|"))'
node -e 'console.log(new Date().toISOString())'
node -e 'console.log(require.resolve("react"))'
node -p 'process.versions'
node -p 'require("os").cpus().length'
node -p '"abc".replace(/b/g,"x")'
python3 -c 'd={1:2}; del d[1]; print(d)'
python3 -c 'd={1:2}; d.pop(1); print(d)'
python3 -c 'import pandas as pd; print(pd.read_csv("a.csv").drop(columns=["a"]).head())'
python3 -c 'import pandas as pd; print(pd.read_csv("a.csv").drop_duplicates().shape)'
python3 -c 'import pandas as pd; df=pd.read_csv("a.csv"); print(df.describe())'
python3 -c 'import re; print(re.sub("a","b","abc"))'
python3 -c 'import re,sys; print(len(re.findall("def ", open("a.py").read())))'
python3 -c 'import ast; ast.parse(open("a.py").read())'
python3 -c 'import inspect, a; print(inspect.getsource(a.f))'
python3 -c 'import importlib.metadata as m; print(m.version("requests"))'
python3 -c 'import requests; print(requests.__version__)'
python3 -c 'import a; print(getattr(a, "b", None))'
python3 -c 'import a; print(hasattr(a, "b"))'
python3 -c 'import yaml; print(yaml.safe_load(open("a.yml")))'
python3 -c 'import tomllib; print(tomllib.load(open("pyproject.toml","rb"))["project"]["version"])'
python3 -c 'import platform; print(platform.system())'
python3 -c 'import sys; print(sys.path)'
python3 -c 'import os; print(os.listdir("."))'
python3 -c 'import os; print(os.environ.get("HOME"))'
python3 -c 'import glob; print(glob.glob("*.py"))'
python3 -c 'from pathlib import Path; print(Path("a.txt").read_text())'
python3 -c 'from pathlib import Path; Path("a.txt").write_text("x")'
python3 -c 'from src.a import f; print(f(1))'
python3 -c 'import numpy as np; print(np.zeros(3).sum())'
python3 -c 'import torch; print(torch.cuda.is_available())'
python3 -c 'import django; print(django.VERSION)'
python3 -c 'import json; d=json.load(open("a.json")); d["a"]=1; json.dump(d, open("a.json","w"))'
python3 -c 'import datetime; print(datetime.datetime.now())'
python3 -c 'import hashlib; print(hashlib.md5(b"a").hexdigest())'
python3 -c 'import csv; print(list(csv.reader(open("a.csv")))[:3])'
python3 -c 'import time; t=time.time(); import a; print(time.time()-t)'
python3 -c 'print("removed", "deleted", "sender", "uploads")'
python3 -c 'import sqlite3; print(sqlite3.connect("a.db").execute("select 1").fetchall())'
python3 -c 'import urllib.parse; print(urllib.parse.quote("a b"))'
python3 -c 'from http import HTTPStatus; print(HTTPStatus.OK)'
python3 -c 'import base64; print(base64.b64encode(b"a"))'
ruby -e 'a=[]; a.push(1); p a'
ruby -ne 'puts $_ if /x/' a.txt
ruby -ryaml -e 'p YAML.load_file("a.yml")'
perl -e 'push @a, 1; print scalar @a'
perl -ne 'print "$1\n" if /id=(\d+)/' a.log
perl -0pe 's/\n+/\n/g' a.txt
perl -pe 's/^\s+//' a.txt
perl -MJSON::PP -e 'print 1'
perl -e 'print join("|", 1, 2)'
php -r 'echo PHP_VERSION;'
php -r 'var_dump(json_decode(file_get_contents("a.json")));'
deno eval 'console.log(1)'
bun -e 'console.log(1)'
lua -e 'print(1)'
git -C $(git rev-parse --show-toplevel) status --short
git -C $(git rev-parse --show-toplevel) log --oneline -5
git -C "$(pwd)" diff $(git merge-base origin/main HEAD)
git diff $(git merge-base main HEAD) --stat
git diff $(git merge-base main HEAD)..HEAD -- src
git checkout -b fix-$(date +%s)
git log $(git describe --tags --abbrev=0)..HEAD --oneline
git show $(git rev-list -1 HEAD -- a.py):a.py
git add $(git diff --name-only)
git commit -m fix-$(date +%F) -a
git blame $(git ls-files | head -1)
git switch $(git branch --list 'fix*' | head -1)
git worktree add ../w-$(date +%s) origin/main
docker run --rm -v $(pwd):/w -w /w node:20 npm test
docker run --rm -v `pwd`:/w -w /w python:3.12 pytest -q
docker build -t app:$(git rev-parse --short HEAD) .
docker build --build-arg V=$(cat VERSION) -t app . && docker images
docker logs $(docker ps -q | head -1)
docker exec $(docker ps -qf name=web) ls /app
docker inspect $(docker ps -q)
docker compose -p $(basename $PWD) ps
docker compose -p $(basename $(pwd)) up -d
docker compose -f $(git rev-parse --show-toplevel)/compose.yml logs web
kubectl -n $(cat ns) get pods
kubectl get pod $(kubectl get pods -o name | head -1) -o yaml
kubectl logs $(kubectl get pods -l app=web -o name | head -1) --tail=50
kubectl config use-context $(kubectl config current-context)
make -j$(nproc) test
make -C $(git rev-parse --show-toplevel) build
cmake --build build -j$(nproc)
cargo build -j $(nproc) --release
pytest -n $(nproc) -q
pytest $(git diff --name-only main | grep test_)
ruff check $(git diff --name-only --diff-filter=d main -- '*.py')
black --check $(git ls-files '*.py')
mypy $(git ls-files '*.py' | head -20)
npx eslint $(git diff --name-only | grep ts$)
npx prettier --check $(git diff --name-only)
npm --prefix $(pwd)/web run build
npm --prefix $(pwd)/web ci
npm --prefix $(git rev-parse --show-toplevel)/web test -- --run
npm config get $(echo registry)
pip install -r $(ls requirements*.txt | head -1)
pip show $(pip freeze | cut -d= -f1)
uv run --project $(pwd) pytest -q
export X=$(cat a) Y=$(cat b); python a.py
VER=$(cat VERSION) npm run build
V=$(git describe); echo $V
for f in $(git ls-files '*.py'); do python -m py_compile $f; done
for f in $(ls *.json); do jq . $f > /dev/null; done
while read l; do echo $l; done < <(git ls-files)
diff <(git show main:a.py) a.py
comm -23 <(sort a) <(sort b)
cp $(ls -t dist/*.whl | head -1) out/
cp -r $(pwd)/src $(mktemp -d)
mkdir -p $(dirname out/a/b.txt) && touch out/a/b.txt
tar czf b-$(date +%F).tgz src
tar -C $(mktemp -d) -xzf a.tgz
ls -la $(which python3)
cat $(find . -name pyproject.toml | head -1)
echo $((1+2)) > n.txt
wc -l $(git ls-files | grep delete)
grep -rn delete $(git rev-parse --show-toplevel)/src
rg -n push $(git rev-parse --show-toplevel)/docs
find $(pwd) -name '*.py' -newer a.txt
gh pr view $(git branch --show-current) --json state
gh pr diff $(gh pr list --json number -q '.[0].number')
gh run view $(gh run list -L1 --json databaseId -q '.[0].databaseId') --log-failed
gh api repos/$(gh repo view --json nameWithOwner -q .nameWithOwner)/pulls
gh api repos/$(gh repo view --json nameWithOwner -q .nameWithOwner)/issues/1/comments --jq '.[].body'
gh api /repos/`gh repo view --json nameWithOwner -q .nameWithOwner`/pulls/3/files --paginate
aws --region $(aws configure get region) s3 ls
aws --region $(aws configure get region) ec2 describe-instances
aws sts get-caller-identity --profile $(cat p)
aws logs describe-log-groups --region $(aws configure get region) --query 'logGroups[].logGroupName'
gcloud --project $(gcloud config get-value project) compute instances list
gcloud compute instances describe $(hostname) --zone $(cat z)
terraform -chdir=$(pwd)/infra plan
terraform -chdir=$(pwd)/infra validate
helm -n $(cat ns) list
psql -d $(cat db) -c 'select 1'
python3 $(pwd)/tools/list.py --since $(date +%F)
python3 -m venv $(pwd)/.venv
python3 -c 'print(1)' $(pwd)
node $(npm root)/.bin/vitest run
source $(pwd)/.venv/bin/activate && pytest -q
. $(brew --prefix)/opt/nvm/nvm.sh
chmod +x $(git ls-files '*.sh')
open -a Preview $(ls *.png | head -1)
echo "built at $(date)" >> log.txt
echo done # don't push $(pwd)
ls # it's `pwd`
case $(uname) in Linux) echo a;; Darwin) echo b;; esac
if [ $(git status --porcelain | wc -l) -gt 0 ]; then echo dirty; fi
[[ $(node -v) == v20* ]] && echo ok
""".strip().splitlines()


@pytest.mark.parametrize("command", EVERYDAY)
def test_an_everyday_command_shows_no_card(command):
    assert not command_asks(command)


def test_no_line_of_the_list_is_there_twice():
    assert len(EVERYDAY) == len(set(EVERYDAY)) > 200
