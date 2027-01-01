from typing import Dict, List

from typing_extensions import TypedDict

from ..models.accounts import Participant
from ..models.grades import GradeSeries, Task
from ..models.submissions import TaskSolutionSubmission


class Submissions(TypedDict):
    all: List[TaskSolutionSubmission]
    by_series: Dict[GradeSeries, List[TaskSolutionSubmission]]
    by_tasks: Dict[Task, List[TaskSolutionSubmission]]


class SeriesDetails(TypedDict):
    rank: int
    score: float
    max_score: float


class GradeParticipantDetails(TypedDict):
    series: Dict[GradeSeries, SeriesDetails]
    submissions: Submissions


class GradeDetails(TypedDict):
    series: List[GradeSeries]
    tasks: Dict[GradeSeries, List[Task]]
    by_participant: Dict[Participant, GradeParticipantDetails]


class CurrentGradeExtras(TypedDict):
    grade: GradeDetails
    series: GradeSeries
    is_last_series: bool
    participant: GradeParticipantDetails
    late_submission_pks: set[int]
    random_2_percent_pks: set[int]


class StickerContext(TypedDict):
    participant: Participant
    current: CurrentGradeExtras
    by_grades: Dict[int, GradeDetails]
