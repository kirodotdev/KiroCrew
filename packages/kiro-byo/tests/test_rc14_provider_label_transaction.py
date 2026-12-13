"""RC3 split label regression. Synthetic facade/owner fixtures, not host E2E."""
from pathlib import Path
import pytest
from kiro_byo.host import crew_provider_labels as labels, backend_patch as patch
from kiro_byo.host import integration_manager as im

OWNER = '''from kiro_crew.acp_backends import (
    ACP_BACKEND_KIRO,
    ACP_BACKEND_KAS,
)
PROVIDER_LABEL_DEFAULT = "acp"
PROVIDER_LABEL_KAS = "kas"
PROVIDER_LABEL_BY_BACKEND: dict = {
    ACP_BACKEND_KIRO: PROVIDER_LABEL_DEFAULT,
    ACP_BACKEND_KAS: PROVIDER_LABEL_KAS,
}
'''
FACADE = '''from kiro_crew.acp.provider_labels import (
    PROVIDER_LABEL_DEFAULT,
    PROVIDER_LABEL_BY_BACKEND,
)
from kiro_crew.agent_sdk.backends import ACP_BACKENDS_APPROVE_FOR_ME
'''
LEGACY = OWNER.replace('from kiro_crew.acp_backends import (','from kiro_crew.acp_backends import (') + '''from kiro_crew.agent_sdk.backends import (
    ACP_BACKENDS_APPROVE_FOR_ME,
)
'''


def make_target(tmp_path, facade=FACADE, owner=OWNER):
    crew = tmp_path / 'site' / 'kiro_crew'
    (crew / 'acp').mkdir(parents=True)
    (crew / 'acp/types.py').write_text(facade)
    if owner is not None:
        (crew / 'acp/provider_labels.py').write_text(owner)
    if owner is None or not labels.split_layout(facade):
        raise labels.PatchError('current split owner required')
    patch.patch_text(labels.OWNER, owner)
    patch.patch_text(labels.TYPES, facade)
    inventory=[labels.OWNER, labels.TYPES]
    m={'files':inventory}
    c={'transformer':'adaptive12','generated_files':inventory,'semantic_unpinned_files':inventory}
    return im.IntegrationTarget('0.15.0-rc.6', crew, crew.parent, tmp_path, 'test', m, c)


def test_split_transaction_inventory_and_idempotence(tmp_path):
    target = make_target(tmp_path)
    assert target.manifest['files'] == [labels.OWNER, labels.TYPES]
    assert target.generated_files == {labels.OWNER, labels.TYPES}
    assert target.compatibility['generated_files'] == target.compatibility['semantic_unpinned_files']
    home = tmp_path / 'home'
    plans, outputs, hashes, _, _ = im._prepare_seam_install_plans(target, home, target.crew_version)
    assert not labels.closure_issues(outputs)
    assert len(hashes) == 2
    for plan in plans:
        assert plan['backup_text'] == plan['dst'].read_text()
        assert patch.inspect(plan['rel'], plan['output_text']).state == 'patched'
    im._persist_install_baselines(plans)
    for plan in plans:
        im._atomic_write_text(plan['output_text'], plan['dst'])
    again, outputs2, _, _, _ = im._prepare_seam_install_plans(target, home, target.crew_version)
    assert outputs2 == outputs
    assert all(p['backup_text'] is None for p in again)


def test_legacy_inventory_rejected(tmp_path):
    with pytest.raises(labels.PatchError):
        make_target(tmp_path, LEGACY, None)
    assert patch.inspect(labels.TYPES, LEGACY).state == 'incompatible'


@pytest.mark.parametrize('owner,facade', [
    (None,FACADE), (OWNER+'PROVIDER_LABEL_DEFAULT = "acp"\n',FACADE),
    (OWNER,FACADE+'PROVIDER_LABEL_DEFAULT = "acp"\n'),
    (OWNER.replace('"acp"','"bad"'),FACADE),
    (OWNER.replace('ACP_BACKEND_KIRO: PROVIDER_LABEL_DEFAULT,','ACP_BACKEND_KIRO: PROVIDER_LABEL_DEFAULT,\n    ACP_BACKEND_KIRO: PROVIDER_LABEL_DEFAULT,'),FACADE),
    (OWNER,FACADE.replace('PROVIDER_LABEL_DEFAULT,','PROVIDER_LABEL_DEFAULT as OTHER,')),
    (OWNER+'PROVIDER_LABEL_KIRO_BYO = "kiro_byo"\n',FACADE),
    (OWNER,FACADE+'from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO_BYO\n'),
])
def test_invalid_split_refuses_before_plan(tmp_path, owner, facade):
    with pytest.raises(labels.PatchError):
        make_target(tmp_path, facade, owner)


def test_missing_owner_not_closed():
    assert labels.closure_issues({labels.TYPES:patch.patch_text(labels.TYPES,FACADE)})


def test_wrong_mapping_not_fixed_point():
    owner = patch.patch_text(labels.OWNER, OWNER).replace('ACP_BACKEND_KIRO_BYO: PROVIDER_LABEL_KIRO_BYO','ACP_BACKEND_KIRO_BYO: PROVIDER_LABEL_DEFAULT')
    assert patch.inspect(labels.OWNER,owner).state == 'incompatible'


def test_stale_legacy_backup_refused(tmp_path):
    target = make_target(tmp_path)
    home = tmp_path/'home'
    backup = im._backup_for(home,target.crew_version,labels.TYPES)
    backup.parent.mkdir(parents=True)
    backup.write_text(LEGACY)
    with pytest.raises(im.IntegrationError,match='backup layout differs'):
        im._prepare_seam_install_plans(target,home,target.crew_version)


def test_both_files_rollback_if_second_write_fails(tmp_path, monkeypatch):
    target = make_target(tmp_path)
    home = tmp_path/'home'
    monkeypatch.setattr(im,'resolve_target',lambda *_:target)
    monkeypatch.setattr(im,'migrate_legacy_data',lambda *_:None)
    monkeypatch.setattr(im,'_append_dashboard_install_plans',lambda *a:([],target.crew_package/'no-dist'))
    # Other seams absent from this fixture: test the actual pair closure only.
    monkeypatch.setattr(im,'byo_import_closure_issues',labels.closure_issues)
    orig = im._atomic_write_text
    def fail_after_write(text,path):
        orig(text,path)
        if path == target.crew_package/'acp/types.py':
            raise OSError('injected second label write failure')
    monkeypatch.setattr(im,'_atomic_write_text',fail_after_write)
    with pytest.raises(im.IntegrationError,match='injected second label write failure'):
        im.install_from_app(tmp_path,home,version='0.7.6',confirm_host_modification=True)
    assert (target.crew_package/'acp/types.py').read_text() == FACADE
    assert (target.crew_package/'acp/provider_labels.py').read_text() == OWNER


def test_reject_two_definition_owners(tmp_path):
    with pytest.raises(labels.PatchError, match='current split owner required'):
        make_target(tmp_path, LEGACY, OWNER)


def test_reject_stale_same_layout_backup_after_install(tmp_path):
    target = make_target(tmp_path)
    home = tmp_path/'home'
    plans, _, _, _, _ = im._prepare_seam_install_plans(target, home, target.crew_version)
    im._persist_install_baselines(plans)
    for plan in plans:
        im._atomic_write_text(plan['output_text'], plan['dst'])
    backup = im._backup_for(home,target.crew_version,labels.OWNER)
    backup.write_text(OWNER.replace('"kas"','"old-kas"'))
    with pytest.raises(im.IntegrationError,match='does not reproduce'):
        im._prepare_seam_install_plans(target,home,target.crew_version)
