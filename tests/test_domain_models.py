import uuid

from ai_video.db import SessionLocal, init_db
from ai_video.domain.enums import ArtifactStatus, ArtifactType, ProjectStatus
from ai_video.domain.models import Artifact, Project


def test_create_project_and_artifact():
    init_db()
    session = SessionLocal()
    try:
        project = Project(
            id=uuid.uuid4(),
            title="Demo",
            source_prompt="一只猫的旅行",
            status=ProjectStatus.CREATED,
        )
        session.add(project)
        session.flush()
        artifact = Artifact(
            id=uuid.uuid4(),
            project_id=project.id,
            artifact_type=ArtifactType.CREATIVE_BRIEF,
            title="Brief",
            version_number=1,
            status=ArtifactStatus.DRAFT,
            content_json={"summary": "cat trip"},
            schema_version="1",
        )
        session.add(artifact)
        session.commit()
        loaded = session.get(Project, project.id)
        assert loaded is not None
        assert loaded.source_prompt == "一只猫的旅行"
    finally:
        session.close()
