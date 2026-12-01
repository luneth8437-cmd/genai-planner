"""闭环编排。对外用 ``PlannerPipeline`` 或 ``run_pipeline``。"""

from .service import PipelineConfig, PlannerPipeline


def run_pipeline(*, root=None, planner_dir=None, week_start=None, mode="auto",
                 config: PipelineConfig | None = None) -> dict:
    return PlannerPipeline(root, planner_dir=planner_dir, config=config).run(
        week_start=week_start, mode=mode)


__all__ = ["PlannerPipeline", "PipelineConfig", "run_pipeline"]
