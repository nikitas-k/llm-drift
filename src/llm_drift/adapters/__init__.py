from .anthropic import Anthropic
from .openai_compat import OpenAICompat
from .openai_responses import OpenAIResponses

ADAPTERS = {
    "anthropic": Anthropic,
    "openai_responses": OpenAIResponses,
    "openai_compat": OpenAICompat,
}
