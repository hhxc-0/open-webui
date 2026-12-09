"""Classify prompt destinations using the connections the dispatchers actually use."""


def _connection_type(config, urls, index, default):
    if not isinstance(index, int) or not 0 <= index < len(urls):
        return 'unknown'
    connection = config.get(str(index), config.get(urls[index], {})) or {}
    if not connection.get('enable', True):
        return 'unknown'
    value = connection.get('connection_type', default)
    return value if value in ('local', 'external') else 'unknown'


def model_destination(model, models, config, seen=frozenset()):
    if not model or model.get('id') in seen:
        return 'unknown'
    seen = seen | {model.get('id')}
    if model.get('pipe') or model.get('agent'):
        return 'unknown'

    base_id = (model.get('info') or {}).get('base_model_id')
    if base_id:
        base = models.get(base_id) or models.get(base_id.split(':', 1)[0])
        return model_destination(base, models, config, seen)

    owner = model.get('owned_by')
    if owner == 'router':
        router = next((item for item in config.get('router.models') or [] if item['id'] == model['id']), {})
        routes = (router.get('meta') or {}).get('routes') or []
        # The Decisions endpoint can also receive the prompt. It has no connection scope.
        if any(route.get('condition') for route in routes):
            return 'unknown'
        destinations = {model_destination(models.get(route.get('model_id')), models, config, seen) for route in routes}
        return next(iter(destinations)) if len(destinations) == 1 else 'unknown'

    if owner == 'openai':
        if model.get('owner_id') and model.get('base_url', '').startswith('tether://'):
            return 'local'
        return _connection_type(
            config.get('openai.api_configs') or {}, config.get('openai.api_base_urls') or [], model.get('urlIdx'), 'external'
        )

    if owner == 'ollama':
        indexes = (model.get('ollama') or {}).get('urls') or []
        destinations = {
            _connection_type(config.get('ollama.api_configs') or {}, config.get('ollama.base_urls') or [], idx, 'local')
            for idx in indexes
        }
        return next(iter(destinations)) if len(destinations) == 1 else 'unknown'

    return 'unknown'


def prompt_filter_policy(settings, destinations):
    if not settings.get('rules'):
        return 'skip'
    if settings.get('scope') == 'all':
        return 'filter'
    if not destinations or 'unknown' in destinations:
        return 'unknown'
    return 'filter' if 'external' in destinations else 'skip'


SCOPE_CONFIG_KEYS = (
    'openai.api_base_urls',
    'openai.api_configs',
    'ollama.base_urls',
    'ollama.api_configs',
    'router.models',
    'task.model.default',
    'task.model.external',
)
