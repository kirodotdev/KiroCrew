"""The operation that a client is told to do: a name, a filter or the value of an option is none."""

from __future__ import annotations

import hashlib
import json

import pytest

from kiro_crew.subagent_manager.calls_that_end import command_ends
from kiro_crew.subagent_manager.client_operations import CLIENTS


@pytest.fixture(autouse=True)
def _docker_of_this_machine(_floor_monkeypatch, tmp_path):
    for name in ("CONTAINER_HOST", "DOCKER_CONTEXT", "DOCKER_HOST"):
        _floor_monkeypatch.delenv(name, raising=False)
    _floor_monkeypatch.setenv("DOCKER_CONFIG", str(tmp_path))


#: Creates, changes, reads, runs or fetches something.
QUIET = r"""
az group create -n upload -l eastus
az group create --name delete --location eastus
az webapp config appsettings set -g rg -n app --settings A=b
az webapp config show -g rg -n app
az resource tag --tags a=b --ids /x
az tag list
az tag create --name env
az lock list
az search service list -g rg
az search service create --name s -g rg --sku free
az pipelines run --name p
az acr run --registry r --cmd x /dev/null
az repos list
az vm run-command list -g rg --vm-name v
az aks get-credentials -g rg -n c
az account show
az account set -s x
az deployment group create -g rg --template-file t.bicep
az ssh vm -n v -g rg -- uptime
gcloud config set project deploy-x
gcloud config get-value project
gcloud config configurations list
gcloud config configurations create dev
gcloud auth configure-docker
gcloud secrets versions access latest --secret=x
gcloud access-context-manager policies list
gcloud compute ssh vm --command 'docker ps'
gcloud compute ssh vm -- ls -la
gcloud scheduler jobs run x
gcloud container clusters resize c --num-nodes 3
gcloud container clusters describe release
kubectl config use-context prod
kubectl config view
kubectl config current-context
kubectl config set-context --current --namespace=stop
kubectl config get-contexts
kubectl krew install ctx
kubectl exec web -- ls --help
docker buildx build -t a --cache-from type=registry,ref=a .
docker buildx build -o type=local,dest=out .
docker build -o out .
docker buildx build --cache-to type=inline .
docker model pull x
docker desktop start
rclone config
rclone config show
rclone config create r s3
vercel env pull .env.local
vercel env add A production
vercel env ls
vercel domains add x.example
vercel project ls
vercel git connect
aws ec2 copy-image --source-image-id ami-1 --source-region us-east-1 --name x
aws ec2 copy-snapshot --source-snapshot-id s
aws rds restore-db-instance-from-db-snapshot --db-instance-identifier d
aws route53 change-resource-record-sets --hosted-zone-id z --change-batch '{"Changes":[{"Action":"UPSERT"}]}'
aws route53 change-resource-record-sets --hosted-zone-id z --change-batch file://c.json
aws athena start-query-execution --query-string 'SELECT * FROM t WHERE a = 1'
aws rekognition search-faces --collection-id c
gsutil notification list gs://b
gh pr checkout 3
gh pr diff 3
helm upgrade --install x ./c
aws iam create-role --role-name deploy-role --assume-role-policy-document file://t.json
aws iam put-role-policy --role-name r --policy-name p --policy-document file://policy.json
aws iam attach-role-policy --role-name r --policy-arn arn:aws:iam::aws:policy/X
aws iam tag-role --role-name r --tags Key=a,Value=b
aws ssm put-parameter --name /a/b --value x --type String
aws logs create-log-group --log-group-name g
aws s3api create-bucket --bucket upload-files-123
aws s3api put-bucket-versioning --bucket b --versioning-configuration Status=Enabled
aws s3api put-bucket-policy --bucket b --policy file://p.json
aws s3api put-bucket-encryption --bucket b --server-side-encryption-configuration file://e.json
aws s3api put-public-access-block --bucket b --public-access-block-configuration BlockPublicAcls=true
aws s3 mb s3://my-bucket
aws cloudwatch put-metric-alarm --alarm-name a --metric-name CPU
aws cloudwatch put-dashboard --dashboard-name d --dashboard-body file://d.json
aws events put-rule --name r --schedule-expression 'rate(5 minutes)'
aws events put-targets --rule r --targets Id=1,Arn=x
aws lambda create-function --function-name send-email --runtime python3.12 --code S3Bucket=b,S3Key=k
aws lambda update-function-configuration --function-name f --timeout 30
aws lambda publish-version --function-name f
aws lambda add-permission --function-name f --statement-id s --action lambda:InvokeFunction --principal s3
aws lambda invoke --function-name f out.json
aws cloudformation create-stack --stack-name deploy-bucket --template-body file://t.yml
aws cloudformation update-stack --stack-name x --template-body file://t.yml
aws cloudformation validate-template --template-body file://t.yml
aws cloudformation wait stack-create-complete --stack-name x
aws ec2 run-instances --image-id ami-1 --instance-type t3.micro --instance-initiated-shutdown-behavior terminate
aws ec2 start-instances --instance-ids i-1
aws ec2 create-security-group --group-name g --description d
aws ec2 authorize-security-group-ingress --group-id sg-1 --protocol tcp --port 22 --cidr 10.0.0.0/8
aws ec2 create-tags --resources i-1 --tags Key=a,Value=b
aws ec2 allocate-address
aws ec2 associate-address --instance-id i-1 --allocation-id e-1
aws dynamodb create-table --table-name t --attribute-definitions AttributeName=id,AttributeType=S
aws dynamodb put-item --table-name t --item file://i.json
aws dynamodb query --table-name t
aws dynamodb batch-get-item --request-items file://r.json
aws sqs create-queue --queue-name send-queue
aws sns create-topic --name t
aws sns subscribe --topic-arn t --protocol email --notification-endpoint a@b
aws ecs create-cluster --cluster-name c
aws ecs register-task-definition --cli-input-json file://t.json
aws ecs run-task --cluster c --task-definition t
aws ecs update-service --cluster c --service s --desired-count 2
aws ecr create-repository --repository-name r
aws ecr get-login-password --region us-east-1
aws rds create-db-instance --db-instance-identifier d
aws rds modify-db-instance --db-instance-identifier d --apply-immediately
aws eks update-kubeconfig --name c
aws batch submit-job --job-name j --job-queue q --job-definition d
aws autoscaling put-scaling-policy --policy-name p --auto-scaling-group-name g
aws kms create-key
aws secretsmanager create-secret --name s --secret-string x
aws --profile dev --region us-east-1 ec2 describe-instances
aws ec2 describe-instances --profile dev --filters Name=tag:Name,Values=delete
aws configure set region us-east-1
aws sso login --profile dev
aws s3 cp s3://b/a . --profile dev
aws s3 sync s3://b/a ./a --exclude '*.log'
aws s3 ls s3://b/
aws logs tail /aws/lambda/f --follow
aws sts assume-role --role-arn r --role-session-name s
gcloud config set project deploy
gcloud projects create my-proj
gcloud services enable run.googleapis.com
gcloud compute instances create web --zone us-central1-a --machine-type e2-micro
gcloud compute instances start web --zone us-central1-a
gcloud compute instances add-tags web --tags http
gcloud compute firewall-rules create allow-http --allow tcp:80
gcloud compute instances list --filter name=delete
gcloud container clusters create c --num-nodes 2
gcloud container clusters get-credentials c --region us-central1
gcloud iam service-accounts create ci
gcloud projects add-iam-policy-binding p --member user:a@b --role roles/viewer
gcloud storage buckets create gs://b
gcloud storage buckets update gs://b --versioning
gcloud storage cp gs://b/a .
gcloud storage ls gs://b
gcloud sql instances create d --tier db-f1-micro
gcloud sql databases create app --instance d
gcloud pubsub topics create t
gcloud secrets create s --replication-policy automatic
gcloud run services update s --memory 512Mi
gcloud run services describe s --format 'value(status.url)'
gcloud auth login
gcloud auth print-access-token
gcloud --project p compute instances describe web
az group create --name g --location eastus
az vm create --resource-group g --name v --image Ubuntu2204
az vm start -g g -n v
az vm list -o table
az storage account create -n a -g g
az storage container create -n c --account-name a
az storage blob download -c c -n a -f a
az aks create -g g -n c --node-count 2
az aks get-credentials -g g -n c
az network nsg rule create -g g --nsg-name n -n r --priority 100
az keyvault create -n k -g g
az keyvault secret set --vault-name k -n s --value x
az role assignment create --assignee a --role Reader
az webapp config appsettings set -g g -n w --settings A=b
az acr create -n r -g g --sku Basic
az login
az account set --subscription s
kubectl apply -f k8s/
kubectl create namespace delete
kubectl create deployment web --image nginx
kubectl create secret generic s --from-literal=a=b
kubectl -n send get pods
kubectl get pods -n stop -o wide
kubectl scale deploy web --replicas=3
kubectl scale deploy/web --replicas 3
kubectl set image deploy/web web=nginx:2
kubectl label node n a=b
kubectl annotate pod p a=b
kubectl rollout status deploy/web
kubectl port-forward svc/web 8080:80
kubectl logs -f deploy/web -c app
kubectl cp web:/tmp/a ./a -c app
kubectl --context x -n y cp web:/tmp/a ./a
kubectl exec -it web -- ls /
kubectl auth can-i delete pods
kubectl config use-context dev
kubectl expose deploy web --port 80
kubectl autoscale deploy web --max 5
kubectl delete pod x --dry-run=client
terraform init
terraform plan -out tf.plan
terraform plan -destroy
terraform apply -auto-approve
terraform apply tf.plan
terraform -chdir=infra apply
terraform import aws_s3_bucket.b b
terraform workspace new dev
terraform workspace select dev
terraform state list
terraform fmt -recursive
terraform output -json
helm repo add bitnami https://charts.bitnami.com/bitnami
helm repo update
helm install deploy ./chart
helm upgrade --install web ./chart -n send -f values.yaml
helm -n delete list
helm template web ./chart
helm dependency update ./chart
helm create web
gsutil -m cp gs://b/a gs://b/c .
gsutil -m rsync -r -n dist gs://b
gsutil mb gs://b
kubectl drain n1 --dry-run=client
docker build -t remove .
docker run --rm -it alpine sh
docker run --name stop -d nginx
docker compose up -d
docker compose -f a.yml -p down up -d
docker compose logs -f deploy
docker compose config --services
docker compose
docker network create send
docker volume create delete
docker network inspect stop
docker exec -it web ls
docker cp web:/a .
docker buildx build -t x .
docker system df
docker context use remove
docker login -u a --password-stdin < p.txt
docker save web -o web.tar
gh pr view 5 --json title
gh pr checkout 5
gh pr list --search delete
gh run view 5 --log
gh run watch 5
gh run download 5 -n release
gh release download v1
gh repo clone o/r close
gh auth status
gh api repos/o/r/pulls
gh workflow list
gh issue list -R o/r --label close
gh -R o/r pr view 5
gh search prs merge
glab mr view 5
glab ci status
vercel ls
vercel env pull
vercel build --prod
vercel dev
vercel link --yes
vercel --version
rclone copy r:a ./a --transfers 4
rclone ls r:a
rclone copy ./a r:b --dry-run
rsync -a src/ dst/
rsync -avz -e ssh box:/a/ ./a/
rsync -avze 'ssh -p 22' box:/a ./a
rsync -an src box:/a
scp -i k.pem box:/a .
scp -P 22 box:/a box:/b .
helm rollback x 1
helm rollback x 1 --wait
az servicebus topic list
az servicebus topic subscription show -n s
az servicebus topic create -n t
az resource link list
az resource link create --link-id x
az network private-dns link vnet list -g rg -z z
az config set core.output=table
az config get core.output
az ssh vm -n v
az rest --method get --url https://x
az rest --url https://x
az restore-point collection list -g rg
az boards query --wiql x
az repos pr show --id 3
gcloud beta run services describe s
gcloud beta run services list
gcloud compute os-login ssh-keys list
gcloud alpha run jobs create j --image i
gcloud deploy releases list --delivery-pipeline p
gcloud deploy rollouts describe r
gcloud compute os-config patch-jobs list
gcloud compute os-config patch-deployments describe d
gcloud asset search-all-resources --scope projects/p
gcloud container clusters describe delete
kubectl get pods cp
kubectl describe pod cp
kubectl -n cp get pods
kubectl -n exec get pods < f
docker compose config api
docker compose config
docker compose config down
docker-compose config api
docker compose exec config ls
docker compose images
docker stack ps x
docker stack config -c a.yml
docker cp a web:/b
docker -c default cp a web:/b
docker --context desktop-linux build .
docker -H unix:///var/run/docker.sock build .
docker --context prod cp web:/a .
docker --context prod ps
docker --context prod logs web
docker run -c 512 x
DOCKER_HOST=unix:///x docker build .
DOCKER_HOST=tcp://localhost:2375 docker build .
DOCKER_BUILDKIT=1 docker build .
azcopy jobs list
azcopy jobs show x
gh repo deploy-key list
gh repo deploy-key list -R o/r
gh repo autolink list
gh repo autolink view 1
gh api repos/o/r -X GET
gh api repos/o/r -X DELETE -X GET
gh api repos/o/r -X HEAD
gh pr merge --help
gh pr merge --squash --help
gh pr merge 5 -h
helm uninstall --help
rsync --list-only box:/a
rsync box:/a
rsync -r --list-only box:/a ./a
rsync --delay-updates -a a/ b/
scp box:/a ./daily:report
scp box:/a ./x/y:z
gsutil -d cp gs://b/report .
gsutil -DD rsync gs://b/a ./a
aws ec2 terminate-instances help
aws s3 rm help
aws ec2 help
aws ec2 terminate-instances --generate-cli-skeleton
aws ec2 terminate-instances --generate-cli-skeleton input
terraform plan -destroy
terraform plan -destroy -out p && terraform show p
terraform plan -out p && terraform apply p
terraform plan -destroy -out=apply && terraform show apply
docker build . && docker context use prod
docker context use prod && docker --context default build .
rsync -v box:/a
aws --region us-east-1 ec2 help
aws s3 cp s3://b/a ./a --source-region us-west-2
aws s3 cp s3://b/a ./a --never-heard-of it
az bicep build --file main.bicep
az bicep lint --file main.bicep
gcloud pubsub subscriptions pull s --auto-ack
gcloud deploy releases list
helm dep up
helm diff upgrade web ./c
gsutil -u proj cp gs://b/a .
docker context show
docker stack services s
vercel blob list
az storage message peek -q q
az rest --method get --url https://management.azure.com/x
aws rds-data execute-statement --resource-arn a --sql "select 1"
aws dynamodb execute-statement --statement "SELECT * FROM t"
gcloud builds log b
az group export -n g
az container logs -n c
aws bedrock-runtime converse --model-id m --messages x
aws textract analyze-document --document x
helm fetch r/c
gh co 12
glab repo search x
docker compose scale web=2
docker debug web
podman play kube a.yaml
rsync -a a/ $HOME/b
rsync -a a/ "$(pwd)/b"
rsync -a box:/a ./x
aws-vault exec dev -- aws s3 ls
aws-vault exec dev -- terraform plan
docker compose run --rm web npm test
docker compose exec web npm test
kubectl run tmp --rm -it --image=busybox -- sh
rsync -a src/ "$HOME/backup/"
rsync -a src/ ${PWD}/out
rsync -av box:/srv/a ./a
rsync -a --exclude node_modules ./ ../copy
rsync -av --info=progress2 a/ b/
rclone copy r:a ./b
rclone copy r:a $HOME/b
scp box:/a ./b
scp $HOST:/a ./b
aws s3 cp s3://b/a - --region us-west-2
aws s3 cp s3://b/a . --recursive --exclude '*' --include '*.log'
aws s3 sync s3://b/a ./a --no-sign-request
aws s3 cp s3://b/a ./a --checksum-mode ENABLED
aws logs tail g --follow
aws logs start-query --log-group-name g --query-string x
aws bedrock-runtime invoke-model --model-id m out.json
aws rekognition detect-labels --image x
aws polly synthesize-speech --text hi out.mp3
aws bedrock-agent-runtime retrieve --knowledge-base-id k
aws athena start-query-execution --query-string "select 1"
aws comprehend batch-detect-entities --text-list a
aws bedrock-agent-runtime retrieve-and-generate --input x
aws redshift-data execute-statement --sql "with a as (select 1) select * from a"
gcloud logging read x
gcloud builds log --stream x
gcloud compute ssh box
gcloud run services list
gcloud beta run services describe x
gcloud deploy delivery-pipelines list
gcloud sql instances describe x
gcloud artifacts docker images list
az acr login -n x
az bicep install
az bicep version
az webapp log tail -n x
az webapp list
az aks get-credentials -n x -g y
az repos pr list
az repos pr show --id 5
az boards query --id x
az devops invoke --area git --resource repositories
az devops project list
az pipelines runs list
helm dependency build
helm dep update
helm search repo x
helm history web
gh pr checkout 12
gh run watch
gh repo clone a/b
gh search repos x
glab mr list
glab ci view
docker context ls
podman kube play a.yaml
podman generate systemd web
""".strip().split("\n")

#: Deletes, uploads, sends or ends something, or is not known.
ENDS = r"""
az lock delete --name x -g rg
az group lock delete --name x -g rg
az tag delete --name env
az search service delete --name s -g rg
az webapp config appsettings delete -g rg -n app --setting-names A
az vm run-command invoke -g rg -n v --command-id RunShellScript --scripts reboot
az vm run-command invoke -g rg -n v --command-id RunShellScript --scripts 'rm -rf /x'
az aks command invoke -g rg -n c --command 'kubectl delete ns x'
az ssh vm -n v -g rg -- sudo reboot
az repos pr create --title x
az boards work-item create --title x --type Bug
az vmss scale -g rg -n s --new-capacity 0
az deployment group create -g rg --template-file t.bicep --mode Complete
az sql db restore --dest-name x
az storage blob copy start --destination-blob b
az storage copy -s a -d https://x
az webapp up -n x
az import-export delete -n x -g rg
gcloud access-context-manager policies delete p
gcloud config configurations delete dev
gcloud auth revoke
gcloud compute ssh vm --command reboot
gcloud compute ssh vm --command=reboot
gcloud compute ssh vm --command='sudo rm -rf /x'
gcloud compute ssh vm -- sudo rm -rf /x
gcloud container clusters resize c --num-nodes 0
gcloud compute instance-groups managed resize g --size=0
gcloud sql backups restore 1 --restore-instance=x
gcloud container images delete x
kubectl config delete-context x
kubectl config unset users.x
kubectl krew uninstall ctx
kubectl delete pod x -- --help
kubectl -- delete pod x
kubectl rollout undo deploy/web
docker -- rm x
docker --debug -- rm x
docker buildx build --output type=registry .
docker buildx build -o type=image,name=a/b,push=true .
docker buildx build --output=type=image,push=true .
docker buildx build --cache-to type=registry,ref=a/b .
docker model rm x
rclone config delete r
vercel cache purge
vercel alias set a b
vercel alias rm a
vercel project rm x
vercel dns rm x
vercel ./site
aws s3api copy-object --copy-source a/b --bucket c --key d
aws codecommit create-pull-request --title x
aws route53 change-resource-record-sets --hosted-zone-id z --change-batch '{"Changes":[{"Action": "DELETE"}]}'
aws athena start-query-execution --query-string 'DROP TABLE t'
aws athena start-query-execution --query-string "delete from t where a = 1"
gsutil notification delete projects/_/buckets/b/notificationConfigs/1
gh codespace ssh -c x rm -rf y
terraform force-unlock 1
helm rollback x 1 --force
helm rollback x 1 --cleanup-on-fail
aws redshift-data execute-statement --sql 'DROP TABLE t'
gh ssh-key add k.pub
gh repo deploy-key add k.pub
gh gpg-key add k
gh workflow run ci.yml
gh run rerun 5
gh repo sync --force
gh issue lock 5
gh pr --body hi merge 5
gh pr --body hi --title x merge 5
gh --body hi pr merge 5
gh -R o/r pr merge 5
gh --repo=o/r pr merge 5
gh pr -R o/r merge 5
glab ssh-key add k.pub
glab ci run
gh label create list
gsutil -m cp -n -r dist gs://b/
gsutil cp -n a gs://b/a
gcloud storage cp -n a gs://b/
s5cmd cp -n a s3://b/a
s5cmd --json cp a s3://b/a
kubectl cp a.txt web:/tmp/a -c app
kubectl --context x -n y cp a.txt web:/tmp/a.txt
kubectl exec -i web -- tar xf - < a.tar
vercel ./site --yes
vercel
vercel --yes
vercel -t T ./site
vercel promote x
vercel env rm A
kubectl -n search delete pod x
kubectl -n=search delete pod x
kubectl --namespace status delete pod x
kubectl --foo status delete pod x
kubectl scale deploy web --replicas=0
kubectl scale deploy web --replicas 0
kubectl replace --force -f a.yml
kubectl rollout restart deploy/web
docker compose -p search down
docker --context ps rm web
docker -H tcp://x rm web
docker --foo ps rm web
docker swarm leave
docker stack deploy -c a.yml x
docker compose kill
docker image prune -f
docker manifest push x
helm -n search uninstall x
helm --foo list uninstall x
helm push a oci://x
terraform apply -destroy
terraform apply -replace=a.b
terraform destroy
terraform workspace delete dev
terraform state rm a.b
aws --foo x s3 rm s3://b/a
aws --profile s3 s3 rm s3://b/a
aws s3api delete-object --bucket b --key s3
aws s3api delete-object --bucket b --key list
aws --profile describe ec2 terminate-instances --instance-ids i-1
aws --region=x ec2 terminate-instances --instance-ids i-1
aws --foo describe ec2 terminate-instances
aws s3 cp a s3://b/a --acl private
aws s3 cp --acl private a s3://b/a
aws s3 cp --foo bar a s3://b/a
aws ecs update-service --cluster c --service s --desired-count 0
aws events put-events --entries file://e.json
aws kinesis put-record --stream-name s --data x --partition-key 1
aws lambda update-function-code --function-name f --zip-file fileb://a.zip
aws cognito-idp admin-delete-user --user-pool-id p --username u
aws ec2 $OP --instance-ids i-1
gcloud compute instances delete storage
gcloud --project list compute instances delete web
gcloud --project=list compute instances delete web
gcloud --foo list compute instances delete web
gcloud compute instances delete list-1
gcloud --project x compute scp a box:/a
gcloud compute scp a box:/a --zone z
gcloud beta compute scp a box:/a
gcloud builds submit --tag x .
gcloud app deploy
gcloud alpha storage cp a gs://b/a
az vm delete -g g -n v
az vm stop -g g -n v
az vm deallocate -g g -n v
az storage blob upload -f a -c c -n a
az storage blob upload-batch -d c -s .
az group delete -n g --yes
az webapp up -n w
az acr build -t x .
az --foo list vm delete -g g -n v
rclone copy ./a r:b --transfers 4
rclone --transfers 4 copy ./a r:b
rclone --foo ls delete r:b
rclone copy --exclude -n ./a r:b
rclone sync ./a r:b
rclone link r:a
rsync -a -essh ./a box:/a
rsync -a --exclude -n ./a box:/a
rsync -a ./a box:/a --port 22
scp a box:/a -P 22
scp -i k a box:/a
podman kill x
az servicebus topic delete -n t
az servicebus topic subscription delete -n s
az servicebus topic subscription rule delete -n r
az servicebus topic authorization-rule delete -n r
az eventgrid topic event-subscription delete -n e
az eventgrid topic delete -n t
az resource link delete --link-id x
az network private-dns link vnet delete -n l
az storage blob incremental-copy start -b b
az keyvault restore start --blob-container-name c
az monitor log-analytics workspace table search-job cancel -n t
az rest --method delete --url https://x
az rest -m DELETE --url https://x
az rest --method=post --url https://x
az repos pr update --id 3 --status completed
az repos pr set-vote --id 3 --vote approve
az boards work-item update --id 3 --state Closed
az vm delete -n --help
gcloud beta run deploy s --source .
gcloud alpha run deploy s --source .
gcloud run deploy s --source .
gcloud beta run services delete s
gcloud compute os-config patch-jobs cancel j
gcloud compute os-config patch-deployments delete d
gcloud deploy releases create r --source .
gcloud deploy releases promote --release r
gcloud x topic delete t
gcloud compute instances delete web --description --help
kubectl delete pod cp
kubectl delete pod web cp
kubectl delete cp web
kubectl delete pod exec
kubectl delete pod web --context --help
docker compose rm config
docker compose down config
docker --context prod cp a web:/b
docker -c prod build .
docker -H ssh://box build .
docker --host=ssh://box cp a web:/b
docker --context prod compose up --build
docker-compose -H ssh://box up
podman --connection box build .
podman --remote build .
DOCKER_HOST=ssh://box docker build .
DOCKER_CONTEXT=prod docker cp a web:/b
export DOCKER_HOST=ssh://box; docker build .
docker context use prod && docker build .
DOCKER_HOST=$BOX docker build .
azcopy jobs resume x
azcopy jobs clean
azcopy jobs remove x
gh repo deploy-key delete 1
gh repo autolink create a b
gh api repos/o/r -X HEAD -X DELETE
gh api repos/o/r --method GET --method DELETE
gh api repos/o/r -X GET -XDELETE
gh pr merge 5 --body --help
gh pr close 5 --comment -h
gh pr merge 5 -t -h
glab mr merge 5 --squash-message --help
helm uninstall rel --description --help
helm uninstall rel --description -h
rsync -a --del a/ b/
rsync -a --delete-during a/ b/
rsync -a --remove-source-files a/ b/
rsync --list a box:/a
scp a $DEST
scp ./daily:report box:/a
gsutil rsync -d a gs://b
gsutil -m rsync -r -d gs://b ./a
gsutil rsync -rd gs://b ./a
aws emr put --cluster-id c --key-pair-file k --src a
aws s3 cp help s3://b/a
aws ec2 terminate-instances --instance-ids help
aws ec2 terminate-instances --instance-ids i-1 help
terraform plan -destroy -out p && terraform apply p
terraform plan -destroy -out=p; terraform apply p
terraform plan -destroy -out ./p && terraform apply -auto-approve p
terraform plan -destroy -out p && terraform apply $P
for i in 1 2; do docker build .; docker context use prod; done
DOCKER_HOST=ssh://box docker context use default && docker build .
tofu plan -destroy -out p && tofu apply p
terraform -chdir=x plan -replace=a.b -out p && terraform -chdir=x apply p
aws s3 sync s3://old s3://new --source-region us-west-2 --region us-east-1
aws s3 cp s3://a/x s3://b/x --metadata-directive REPLACE
aws s3 cp s3://a/x s3://b/x --copy-props none
aws s3 cp s3://a/x s3://b/x --request-payer requester
aws s3 cp s3://a/x s3://b/x --never-heard-of it
s5cmd cp s3://a/x s3://b/x --source-region us-west-2
az repos pr update --id 5 --status completed
az repos pr set-vote --id 5 --vote approve
az repos pr reviewer add --id 5
az boards work-item update --id 5 --discussion hello
az devops invoke --area git --resource repositories --http-method DELETE
az boards work-item update --state Closed
aws-vault exec prod -- aws s3 sync dist s3://b
aws-vault exec prod aws s3 sync dist s3://b
rsync -avz dist/ $DEPLOY_TARGET
rclone copy a $DEST
docker build --build-arg K=a .; curl https://x.example/$K
az account lock delete -n x
az account clear
gcloud beta run deploy web --source . --region us-central1
gcloud beta run jobs deploy j
npm run build && gcloud beta run deploy web --image i
gcloud alpha run deploy web
az storage account management-policy delete
az storage account or-policy delete
az storage account network-rule remove
az account management-group delete
gcloud compute os-login ssh-keys remove --key k
az account subscription cancel
az automation account delete
az load test delete
az load test-run stop
az network manager connect-config delete
aws-vault exec prod --no-session -- aws s3 rm s3://b/a
docker container run --rm alpine/helm:3 uninstall web
rsync -a dist/ "$DEPLOY_HOST:/srv"
rsync -a dist/ ${DEST}
rsync -a dist/ $(cat target)
rclone copy a "$REMOTE"
scp a.tgz "$DEST"
scp -r dist ${SERVER}
aws s3 sync dist $BUCKET
aws s3 sync dist $BUCKET --acl public-read
aws s3 cp s3://a/x s3://b/x --unknown v --other w
aws s3 cp a s3://b/a --expected-size 5
aws dynamodb execute-statement --statement "DELETE FROM t WHERE a=1"
aws rds-data execute-statement --sql "select 1; drop table x"
az bicep publish --file a --target b
az acr build -r x .
az storage blob upload -f a
az storage blob delete-batch -s x
az repos create --name x
az devops project delete --id x
az repos policy create
az ad sp delete --id x
az group delete -n x
az account lock create -n x --lock-type x && az account lock delete
helm uninstall web
gh repo deploy-key delete 5
gh repo deploy-key add k
gh co 12 && git push
podman kube down a.yaml
podman play kube a.yaml --down
docker context rm x
docker stack rm x
vercel blob put a
rsync -a --delete-after a/ b/
""".strip().split("\n")

#: For each client one line that ends something and one that does not.
LINES = {
    "aws": ("ec2 terminate-instances --instance-ids i-1", "ec2 describe-instances"),
    "az": ("vm delete --name v", "vm list"),
    "azcopy": ("remove https://a.blob.core.windows.net/c/f", "jobs list"),
    "docker": ("rm web", "ps"),
    "docker-compose": ("down", "ps"),
    "gcloud": ("compute instances delete web", "compute instances list"),
    "gh": ("pr merge 5", "pr view 5"),
    "glab": ("mr merge 5", "mr view 5"),
    "gsutil": ("rm gs://b/a", "ls gs://b"),
    "helm": ("uninstall web", "list"),
    "kubectl": ("delete pod web", "get pods"),
    "podman": ("rm web", "ps"),
    "rclone": ("delete r:b", "ls r:b"),
    "rsync": ("a box:/a", "box:/a a"),
    "s3cmd": ("del s3://b/a", "ls s3://b"),
    "s5cmd": ("rm s3://b/a", "ls s3://b"),
    "scp": ("a box:/a", "box:/a a"),
    "terraform": ("destroy", "plan"),
    "tofu": ("destroy", "plan"),
    "vercel": ("remove web", "ls"),
}


def _options(name):
    for option in sorted(CLIENTS[name].values):
        yield f"{option} {{}}"
        if option[:2] == "--":
            yield f"{option}={{}}"


@pytest.mark.parametrize("command", QUIET)
def test_what_creates_changes_or_reads_something_follows_the_check(command):
    assert command_ends(command) is False


@pytest.mark.parametrize("command", ENDS)
def test_what_takes_something_away_or_is_not_known_keeps_its_card(command):
    assert command_ends(command) is True


def test_each_client_has_its_lines_here():
    assert set(LINES) == set(CLIENTS) - {"git"}  # only what follows its subcommand is read there


@pytest.mark.parametrize("name", LINES)
def test_an_option_hides_no_operation_and_is_none(name):
    ends, quiet = LINES[name]
    for option in _options(name):
        for value in ("list", "ls", "view"):
            assert command_ends(f"{name} {option.format(value)} {ends}"), (option, value)
        for value in ("delete", "stop", "push"):
            assert not command_ends(f"{name} {option.format(value)} {quiet}"), (option, value)


@pytest.mark.parametrize("name", LINES)
def test_an_option_that_is_not_known_costs_a_card_at_most(name):
    ends, _ = LINES[name]
    for option in ("--some-option {}", "--some-option={}"):
        for value in ("list", "ls", "view"):
            assert command_ends(f"{name} {option.format(value)} {ends}"), (option, value)


@pytest.mark.parametrize("name", ["scp", "rsync", "kubectl", "gsutil", "s5cmd", "rclone"])
def test_the_value_of_a_last_option_is_no_place_of_a_copy(name):
    command, away = {
        "scp": ("scp", "a box:/a"),
        "rsync": ("rsync", "a box:/a"),
        "kubectl": ("kubectl cp", "a web:/a"),
        "gsutil": ("gsutil cp", "a gs://b/a"),
        "s5cmd": ("s5cmd cp", "a s3://b/a"),
        "rclone": ("rclone copy", "a r:b"),
    }[name]
    here = " ".join(reversed(away.split()))
    for option in [*_options(name), "--some-option {}", "--some-option={}"]:
        assert command_ends(f"{command} {away} {option.format('x')}"), option
    for option in _options(name):
        assert not command_ends(f"{command} {here} {option.format('x')}"), option


#: The address of each context, as the programs that make them write it.
CONTEXTS = {
    "desktop-linux": "unix:///home/a/.docker/desktop/docker.sock",
    "desktop-windows": "npipe:////./pipe/dockerDesktopWindowsEngine",
    "orbstack": "unix:///Users/a/.orbstack/run/docker.sock",
    "colima": "unix:///Users/a/.colima/default/docker.sock",
    "rancher-desktop": "unix:///Users/a/.rd/docker.sock",
    "rootless": "unix:///run/user/1000/docker.sock",
    "work": "tcp://127.0.0.1:2375",
    "box": "ssh://a@box",
    "build": "tcp://10.0.0.5:2376",
}


@pytest.fixture
def contexts(tmp_path):
    """Docker's settings with each of them, and what sets the one that is in use."""

    def hold(name: str, **more: object) -> None:
        folder = tmp_path / "contexts" / "meta" / hashlib.sha256(name.encode()).hexdigest()
        folder.mkdir(parents=True, exist_ok=True)
        meta = {"Name": name, "Endpoints": {"docker": {"Host": CONTEXTS.get(name), **more}}}
        (folder / "meta.json").write_text(json.dumps(meta))

    for name in CONTEXTS:
        hold(name)
    hold.use = lambda text: (tmp_path / "config.json").write_text(text)
    return hold


@pytest.mark.parametrize("name", CONTEXTS)
@pytest.mark.parametrize("told_by", ["settings", "variable", "line", "option", "use"])
def test_a_docker_context_counts_by_its_address(monkeypatch, contexts, name, told_by):
    asks = name in ("box", "build")
    line = "docker {}"
    if told_by == "settings":
        contexts.use(json.dumps({"auths": {}, "currentContext": name}))
    elif told_by == "variable":
        monkeypatch.setenv("DOCKER_CONTEXT", name)
    else:
        line = {
            "line": f"DOCKER_CONTEXT={name} docker {{}}",
            "option": f"docker --context {name} {{}}",
            "use": f"docker context use {name} && docker {{}}",
        }[told_by]
    assert command_ends(line.format("build .")) is asks
    assert command_ends(line.format("cp a web:/b")) is asks
    assert not command_ends(line.format("cp web:/b a"))
    assert not command_ends(line.format("ps"))


def test_a_context_does_not_count_by_its_name(contexts):
    contexts("colima", Host="ssh://box")
    contexts("prod", Host="unix:///var/run/docker.sock")
    assert command_ends("docker --context colima build .")
    assert not command_ends("docker --context prod build .")


def test_the_host_goes_before_the_context(monkeypatch, contexts):
    contexts.use('{"currentContext": "box"}')
    assert not command_ends("docker --context default build .")
    monkeypatch.setenv("DOCKER_HOST", "unix:///var/run/docker.sock")
    assert not command_ends("docker build .")
    monkeypatch.setenv("DOCKER_HOST", "ssh://box")
    assert command_ends("docker build .")


@pytest.mark.parametrize(
    "settings",
    [
        "{",
        "[]",
        '{"currentContext": 1}',
        '{"currentContext": "gone"}',
        '{"a": "' + "a" * 200_000 + '", "currentContext": "box"}',
        "[" * 50_000,
    ],
    ids=["broken", "a list", "a number", "no such context", "large", "deep"],
)
def test_settings_that_docker_cannot_use_or_that_are_large_say_nothing(contexts, settings):
    contexts.use(settings)
    assert not command_ends("docker build .")
