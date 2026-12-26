// Rules for dragging in the playlist tree. Same as app/playlist_tree.py: only a folder
// holds nodes, and nothing goes into itself or into something below it.

const ROOT_ID = 'ROOT';

const findNode = (nodes, id) => {
    for (const n of nodes || []) {
        if (n.ID === id) return n;
        const hit = findNode(n.Children, id);
        if (hit) return hit;
    }
    return null;
};

/** Is `id` the node `ancestorId` or somewhere below it? */
export const isInSubtree = (tree, ancestorId, id) => {
    const top = findNode(tree, ancestorId);
    return Boolean(top) && findNode([top], id) !== null;
};

/** Id of the node `id` is shown under; 'ROOT' at top level or when it is not in the tree. */
export const findParentId = (tree, id) => {
    for (const n of tree || []) {
        if ((n.Children || []).some((c) => c.ID === id)) return n.ID;
        const found = findParentId(n.Children, id);
        if (found !== ROOT_ID) return found;
    }
    return ROOT_ID;
};

/** 'inside' a row that holds no nodes (playlist, smart list) means "right after it". */
export const dropPosition = (target, position) =>
    position === 'inside' && target.Type !== '0' ? 'after' : position;

/** May `sourceId` be dropped 'inside' / 'before' / 'after' `targetId`? */
export const canDrop = (tree, sourceId, targetId, position) => {
    if (!sourceId || sourceId === targetId) return false;
    if (targetId === ROOT_ID) return position === 'inside';
    const target = findNode(tree, targetId);
    if (!target) return false;
    if (position === 'inside' && target.Type !== '0') return false;
    // Next to a node below the source is inside the source as well.
    return !isInSubtree(tree, sourceId, targetId);
};

/** The playlist routes answer HTTP 200 with `status: "error"` when nothing was written. */
export const requireSuccess = (res) => {
    if (res?.data?.status === 'error') throw new Error('The library refused the change');
    return res;
};
