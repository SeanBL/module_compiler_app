"""Validate a passive, self-contained SVG subset without rewriting its bytes.

lxml handles XML syntax/namespaces with DTD/entity/network loading disabled.
Only static SVG elements and local references are supported. CSS is deliberately
limited to ordinary presentation declarations/simple rules, not a sanitizer.
Unsupported features block publication instead of silently changing artwork.
"""
import math
from pathlib import Path
import re

from lxml import etree

from . import image_policy as policy

SVG = 'http://www.w3.org/2000/svg'
XLINK = 'http://www.w3.org/1999/xlink'
XML = 'http://www.w3.org/XML/1998/namespace'
ELEMENTS = set('svg g defs title desc metadata path rect circle ellipse line polyline '
               'polygon text tspan textPath linearGradient radialGradient stop '
               'clipPath mask pattern marker symbol use switch a style'.split())
CSS_PROPERTIES = set('fill fill-opacity fill-rule stroke stroke-width stroke-opacity '
                     'stroke-linecap stroke-linejoin stroke-miterlimit stroke-dasharray '
                     'stroke-dashoffset opacity color clip-path clip-rule mask marker '
                     'marker-start marker-mid marker-end stop-color stop-opacity '
                     'font-family font-size font-style font-weight font-variant '
                     'text-anchor text-decoration dominant-baseline alignment-baseline '
                     'baseline-shift letter-spacing word-spacing display visibility '
                     'paint-order vector-effect shape-rendering text-rendering '
                     'color-interpolation color-rendering overflow'.split())
FUNCTIONS = set('rgb rgba hsl hsla matrix translate translatex translatey scale scalex '
                'scaley rotate skewx skewy'.split())
LOCAL_ID = re.compile(r'[A-Za-z0-9_.:-]+\Z', re.ASCII)
URL = re.compile(r'''url\s*\(\s*(['"]?)(\#[A-Za-z0-9_.:-]+)\1\s*\)''', re.I | re.ASCII)


def unsafe(reason):
    return policy.ImageProcessingError(
        'SVG_UNSAFE', 'The SVG cannot be safely published: ' + reason + '.',
        'Export a self-contained static SVG using paths, text and internal references, '
        'or supply an original PNG. Remove unsupported features in the authoring tool; '
        'the compiler does not remove educational content automatically.')


def references(value):
    # Disallow CSS escapes/comments that could disguise a URL or active syntax.
    # XML entity spelling has already been decoded by the XML parser.
    if any(c in value for c in ('\\', '@', '/*', '*/')):
        raise unsafe('escaped or unsupported CSS syntax')
    found = []
    for match in URL.finditer(value):
        if len(found) >= policy.MAX_SVG_EXPANDED_NODES:
            raise unsafe('too many internal resource references')
        found.append(match.group(2)[1:])
    remainder = URL.sub('', value)
    if re.search(r'url\s*\(', remainder, re.I):
        raise unsafe('external or unsupported resource references')
    functions = re.findall(r'(?<![A-Za-z_-])([A-Za-z_-]+)\s*\(', remainder)
    if any(f.lower() not in FUNCTIONS for f in functions):
        raise unsafe('unsupported presentation functions')
    return found


def declarations(text):
    result = []
    for declaration in text.split(';'):
        if not declaration.strip():
            continue
        name, separator, value = declaration.partition(':')
        if not separator or name.strip().lower() not in CSS_PROPERTIES:
            raise unsafe('unsupported CSS declarations')
        result.extend(references(value))
        if len(result) > policy.MAX_SVG_EXPANDED_NODES:
            raise unsafe('too many internal resource references')
    return result


def stylesheet(text):
    # Handle ordinary editor-generated .class { fill: ... } rules. Reject
    # at-rules, nesting and escaped syntax rather than approximating their effect.
    if any(c in text for c in ('\\', '@', '/*', '*/')):
        raise unsafe('unsupported stylesheet syntax')
    result, position = [], 0
    # Find delimiters once rather than repeatedly backtracking over long invalid
    # selectors. CSS outside this ordinary static subset is rejected.
    while position < len(text):
        while position < len(text) and text[position].isspace():
            position += 1
        if position == len(text):
            break
        start = text.find('{', position)
        end = text.find('}', start + 1) if start >= 0 else -1
        if start < 0 or end < 0 or '{' in text[start+1:end]:
            raise unsafe('malformed or nested stylesheet rules')
        selector = text[position:start].strip()
        if not selector or not re.fullmatch(r'''[\w\s.#,:>+~\[\]="'|^$*-]+''', selector, re.ASCII):
            raise unsafe('unsupported stylesheet selectors')
        result.extend(declarations(text[start+1:end]))
        if len(result) > policy.MAX_SVG_EXPANDED_NODES:
            raise unsafe('too many internal resource references')
        position = end + 1
    return result


class _PassiveTree:
    """Use lxml's TreeBuilder while enforcing budgets during XML parsing.

    Reject declarations before parsing their contents and count nodes before
    allocating an entire document tree. Parser callback failures can be masked
    by TreeBuilder.close(), so retain the controlled diagnostic for the caller.
    """
    def __init__(self):
        self.builder = etree.TreeBuilder()
        self.count = 0
        self.failure = None

    def reject(self, reason):
        self.failure = unsafe(reason)
        raise self.failure

    def node(self):
        self.count += 1
        if self.count > policy.MAX_SVG_NODES:
            self.reject('too many SVG nodes (limit 10000)')

    def start(self, tag, attributes):
        self.node()
        return self.builder.start(tag, attributes)

    def end(self, tag):
        return self.builder.end(tag)

    def data(self, text):
        self.builder.data(text)

    def comment(self, text):
        self.node()
        return self.builder.comment(text)

    def pi(self, *args):
        self.reject('processing instructions are unsupported')

    def doctype(self, *args):
        self.reject('document declarations and entities are unsupported')

    def close(self):
        return self.builder.close()


def validate_svg(path):
    path = Path(path)
    policy.check_file_size(path.stat().st_size)
    with path.open('rb') as stream:
        blob = stream.read(policy.MAX_SOURCE_BYTES + 1)
    policy.check_file_size(len(blob))
    target = _PassiveTree()
    parser = etree.XMLParser(target=target, resolve_entities=False, load_dtd=False, no_network=True,
                             recover=False, huge_tree=False, remove_pis=False)
    try:
        root = etree.fromstring(blob, parser)
    except (etree.LxmlError, ValueError) as error:
        if target.failure is not None:
            raise target.failure from error
        raise unsafe('malformed XML') from error
    tree = root.getroottree()
    if tree.docinfo.doctype or tree.xpath('//processing-instruction()'):
        raise unsafe('document declarations or processing instructions are unsupported')
    if root.tag != '{' + SVG + '}svg':
        raise unsafe('the root must be an SVG document in the SVG namespace')
    if root.get('viewBox'):
        try:
            if len(root.get('viewBox')) > 256:
                raise ValueError()
            view = [float(v) for v in re.split(r'[\s,]+', root.get('viewBox').strip())]
            if len(view) != 4 or not all(math.isfinite(v) for v in view) or min(view[2:]) <= 0:
                raise ValueError()
        except ValueError as error:
            raise unsafe('invalid viewBox dimensions') from error
    # A viewBox is a coordinate system, not decoded raster pixels. Bound explicit
    # intrinsic lengths; percentage sizing remains controlled by the runtime.
    lengths = []
    factors = {'': 1, 'px': 1, 'pt': 96/72, 'pc': 16, 'in': 96, 'cm': 96/2.54, 'mm': 96/25.4}
    for attr in ('width', 'height'):
        value = root.get(attr)
        if value is None:
            lengths.append(None)
            continue
        if len(value) > 128:
            raise unsafe('unsupported intrinsic dimensions')
        match = re.fullmatch(r'\s*((?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*(px|pt|pc|in|cm|mm|%)?\s*', value)
        if not match or not math.isfinite(float(match[1])) or float(match[1]) <= 0:
            raise unsafe('unsupported intrinsic dimensions')
        number = float(match[1])
        if match[2] == '%':
            if number > 100:
                raise unsafe('intrinsic percentages above 100 are unsupported')
            lengths.append(None)
        else:
            pixels = number * factors[match[2] or '']
            if pixels > policy.MAX_SOURCE_EDGE:
                policy.check_dimensions((pixels, pixels))
            lengths.append(pixels)
    if all(v is not None for v in lengths):
        policy.check_dimensions(tuple(lengths))

    ids, pending, edges, weights = {}, [], {}, {}
    nodes = 0
    for element in root.iter():
        if isinstance(element, etree._Comment):
            continue
        nodes += 1
        if nodes > policy.MAX_SVG_NODES:
            raise unsafe('too many SVG elements (limit 10000)')
        if not isinstance(element.tag, str):
            raise unsafe('XML entities are unsupported')
        name = etree.QName(element)
        if name.namespace != SVG or name.localname not in ELEMENTS:
            raise unsafe('unsupported active or rendering element ' + name.localname)
        identity = element.get('id')
        if identity is not None:
            if not LOCAL_ID.fullmatch(identity) or identity in ids:
                raise unsafe('invalid or duplicated internal identifiers')
            ids[identity] = element
            edges.setdefault(identity, [])
        parent = element.getparent()
        while parent is not None and parent.get('id') is None:
            parent = parent.getparent()
        ancestor_id = parent.get('id') if parent is not None else None
        if identity and ancestor_id:
            edges.setdefault(ancestor_id, []).append(identity)
        owner = identity or ancestor_id
        if owner:
            weights[owner] = weights.get(owner, 0) + 1
        refs = []
        for key, value in element.attrib.items():
            attribute = etree.QName(key)
            local = attribute.localname
            if (local.lower().startswith('on') or local.lower() in {'src', 'base'}
                    or (attribute.namespace not in {None, XLINK, XML})
                    or (attribute.namespace == XML and local not in {'lang', 'space'})
                    or (attribute.namespace == XLINK and local != 'href')):
                raise unsafe('event handlers or unsupported namespaced attributes')
            if local == 'href':
                if not value.startswith('#') or not LOCAL_ID.fullmatch(value[1:]):
                    raise unsafe('only internal fragment links are supported')
                refs.append(value[1:])
            elif local == 'style':
                refs.extend(declarations(value))
            else:
                refs.extend(references(value))
        if name.localname == 'style':
            if element.get('type', 'text/css') != 'text/css':
                raise unsafe('unsupported stylesheet type')
            refs.extend(stylesheet(element.text or ''))
        pending.extend(refs)
        if len(pending) > policy.MAX_SVG_EXPANDED_NODES:
            raise unsafe('too many internal resource references')
        if owner:
            edges.setdefault(owner, []).extend(refs)
    if any(ref not in ids for ref in pending):
        raise unsafe('an internal resource reference has no matching identifier')
    depths, costs = {}, {}
    def visit(identity, active):
        if identity in active or len(active) >= policy.MAX_SVG_REFERENCE_DEPTH:
            raise unsafe('cyclic or overly deep internal references')
        if identity not in depths:
            depth, cost = 1, weights.get(identity, 1)
            for target in edges.get(identity, ()):
                depth = max(depth, 1 + visit(target, active | {identity}))
                cost += costs[target]
                if cost > policy.MAX_SVG_EXPANDED_NODES:
                    raise unsafe('internal reference expansion exceeds the supported budget')
            depths[identity], costs[identity] = depth, cost
        if depths[identity] + len(active) > policy.MAX_SVG_REFERENCE_DEPTH:
            raise unsafe('cyclic or overly deep internal references')
        return depths[identity]
    for identity in ids:
        visit(identity, set())
    if sum(costs[ref] for ref in pending) > policy.MAX_SVG_EXPANDED_NODES:
        raise unsafe('internal reference expansion exceeds the supported budget')
