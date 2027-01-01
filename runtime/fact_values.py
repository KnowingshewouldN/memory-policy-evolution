"""Development-only memory_facts[].value views. Never modify the native row or score it."""
import json
import math

from runtime import native, structured_validation as sv


def literal(value):
    """Only JSON values used in a fact. Null has no readable representation."""
    if type(value) is str:
        return value
    if type(value) in (bool,int) or (type(value) is float and math.isfinite(value)):
        return json.dumps(value,allow_nan=False)
    return None


def atoms(text):
    """Check the original envelope on a disposable view, return the typed atoms."""
    try:
        row=sv._decode(text)
        facts=row['memory_facts']
        if type(facts) is not list or not 1<=len(facts)<=32:
            return None
        view=[]
        for atom in facts:
            value=atom['value']
            if atom['status']=='tombstone':
                if value is not None:return None
                view.append(atom)
                continue
            token=literal(value)
            if not token or not token.strip() or any(ord(c)<32 or 0xD800<=ord(c)<=0xDFFF for c in token):
                return None
            # The historical native checker also enforces its old length cap.
            # This temporary view is never stored, embedded or supplied as evidence.
            view.append(dict(atom,value=token if len(token)<=160 else 'nonempty'))
        check=dict(row,memory_facts=view)
        if native._valid_structured_text(json.dumps(check,allow_nan=False)):
            return facts
    except (KeyError,TypeError,ValueError,RecursionError,OverflowError):
        pass
    return None


def valid(text):
    return atoms(text) is not None


def quote_matches(value,quote):
    """A number or boolean must be quoted in full. Never equate True and 1."""
    token=literal(value)
    return token is not None and (token==quote or
           (type(value) is str and type(quote) is str and len(quote.strip())>=4 and quote in value))


def same_fact(left,right):
    """Bind full or partial fact quotes, allowing display aliases only on value."""
    return isinstance(left,dict) and isinstance(right,dict) and all(
        k in left and (type(left[k]) is type(v) and left[k]==v or
                       k=='value' and literal(v) is not None and literal(v)==literal(left[k]))
        for k,v in right.items())


def same_content(left,right):
    """JSON type-sensitive comparison. Do not alias IDs, True/1 or False/0."""
    return json.dumps(left,sort_keys=True,allow_nan=False)==json.dumps(right,sort_keys=True,allow_nan=False)
