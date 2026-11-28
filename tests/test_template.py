"""The AWS mode CloudFormation template (infra/template.yaml), checked offline against the state machine and worker."""
import re
from pathlib import Path

import yaml

INFRA = Path(__file__).resolve().parent.parent / "infra"
HANDLERS = {
    "backend.worker.handlers.parse",
    "backend.worker.handlers.extract",
    "backend.worker.handlers.embed",
    "backend.worker.handlers.save",
    "backend.worker.autostop.handler",
}


class CfnLoader(yaml.SafeLoader):
    """SafeLoader that turns CloudFormation short tags (!Ref, !Sub, !GetAtt, ...) into their long form."""


def _short_tag(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        value = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)
    return {"Ref" if suffix == "Ref" else f"Fn::{suffix}": value}


CfnLoader.add_multi_constructor("!", _short_tag)

RESOURCES = yaml.load((INFRA / "template.yaml").read_text(), Loader=CfnLoader)["Resources"]
FUNCTIONS = {name: r["Properties"] for name, r in RESOURCES.items() if r["Type"] == "AWS::Lambda::Function"}


def _command(props):
    (command,) = props["ImageConfig"]["Command"]
    return command


def test_account_specific_parameters_have_no_default():
    # A default here would point a stranger's stack at the owner's bucket, and make their CI role trust the owner's repo.
    params = yaml.load((INFRA / "template.yaml").read_text(), Loader=CfnLoader)["Parameters"]
    assert {name for name in ("ExistingBucketName", "GitHubRepository") if "Default" in params[name]} == set()


def test_state_machine_substitutions_fill_every_asl_placeholder():
    (machine,) = [r["Properties"] for r in RESOURCES.values() if r["Type"] == "AWS::StepFunctions::StateMachine"]
    asl_path = INFRA / machine["DefinitionS3Location"]
    placeholders = set(re.findall(r"\$\{(\w+)\}", asl_path.read_text()))
    assert set(machine["DefinitionSubstitutions"]) == placeholders


def test_each_worker_handler_runs_in_exactly_one_function():
    assert sorted(_command(p) for p in FUNCTIONS.values()) == sorted(HANDLERS)


def test_only_save_runs_inside_the_vpc():
    in_vpc = {_command(p) for p in FUNCTIONS.values() if "VpcConfig" in p}
    assert in_vpc == {"backend.worker.handlers.save"}


def test_every_function_logs_to_a_seven_day_log_group():
    for name, props in FUNCTIONS.items():
        log_group = RESOURCES[props["LoggingConfig"]["LogGroup"]["Ref"]]
        assert log_group["Type"] == "AWS::Logs::LogGroup", name
        assert log_group["Properties"]["RetentionInDays"] == 7, name
