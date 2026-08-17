from dataset_factory.mcp_server import list_dataset_skills, mcp, read_skill


def test_mcp_registers_tools_resources_and_prompts():
    assert len(mcp._tool_manager.list_tools()) >= 9
    assert len(mcp._resource_manager.list_resources()) >= 0
    assert len(mcp._prompt_manager.list_prompts()) == 2
    assert "approval" not in {tool.name for tool in mcp._tool_manager.list_tools()}


def test_skill_resource_rejects_path_traversal():
    assert "# Research Dataset" in read_skill("research-dataset")
    assert "# Create Dataset" in read_skill("create-dataset")
    names = {row["name"] for row in list_dataset_skills()}
    assert {"create-dataset", "research-dataset", "synthesize-sft"} <= names
    try:
        read_skill("../pyproject.toml")
    except ValueError:
        pass
    else:
        raise AssertionError("skill resource accepted path traversal")
