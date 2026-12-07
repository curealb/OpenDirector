"""Ark JSON parameter normalization shared by admission and submission."""


def normalize_ark_parameters(parameters):
    result = dict(parameters)
    seconds = result.get('duration')
    if type(seconds) in {int, float} and float(seconds).is_integer():
        result['duration'] = int(seconds)
    return result
