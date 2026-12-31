"""
Tool inputs that several tools share, with the explanation the model sees.

MCP sends each input's name, type and default by itself, so a description only
adds what those can't say, such as limits and special values.
"""
from typing import Annotated, List, Optional, Union

from pydantic import Field

PathOrPaths = Annotated[Union[str, List[str]], Field(description="One path or a list of paths")]
FullPath = Annotated[bool, Field(description="Return full paths instead of just names")]
Page = Annotated[int, Field(description="Page number, starting at 1")]
Extension = Annotated[Optional[str], Field(description="Only files of this type, e.g. '.jpg'")]

CameraMake = Annotated[Optional[str], Field(description="Camera brand, or part of it")]
CameraModel = Annotated[Optional[str], Field(description="Camera model, or part of it")]
Country = Annotated[Optional[str], Field(description="Country where it was taken")]
City = Annotated[Optional[str], Field(description="City where it was taken")]
MinWidth = Annotated[Optional[int], Field(description="In pixels")]
MinHeight = Annotated[Optional[int], Field(description="In pixels")]
HasGps = Annotated[Optional[bool], Field(description="True for only photos with a location, false for only those without")]
TopK = Annotated[int, Field(description="How many of the best matches to consider, at most 25")]
MinScore = Annotated[Optional[float], Field(description=(
    "Leave out matches less similar than this. Usually not needed: with words, even a good match often "
    "scores only about 0.1; between photos scores are much higher."
))]
