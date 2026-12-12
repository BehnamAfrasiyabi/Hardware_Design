"""Planning the copper and the silkscreen of a board before they are drawn.

    board = pcbgeom.read_board("saved.PcbDoc")                 # parts placed
    board = place.moved(board, {"D3": {"y": 32.0, "rotation": 90}})   # a placement tried as data first
    router = world.build(board, clearance=0.254, default_width=0.254, widths={"+5V": 1.0})
    router.route_net("SDA")                                    # searched
    router.draw("+5V", TOP, Pen(10, 20).go("E", x=18).go("NE", y=24).points, 1.0)   # drawn by the designer
    fixer = entries.Fixer(plan.as_board(board, router), clearance=0.254)          # the ends brought to the middle of the pads
    fixer.fix_all()
    report = boardreview.review_board(fixer.board, limits)     # judged before it is sent
    change = plan.difference(board, router)                    # what to delete and place on the saved board

    ground.tie_to_plane(router, board, "C7.2")                 # a lone ground pad tied to the plane
    ground.stitch(router, board, surface, commit=True)         # stitching vias where both layers are solid

    surface = silk.Surface(board, side="top")                  # what a text must keep clear of
    placer = silk.Placer(surface, fixed=silk.texts_of(board))  # pin names and titles stay where they are
    rows = silk.placements(placer.run(silk.designator_jobs(board)))
    report = boardreview.review_board(silk.with_texts(board, rows), limits)       # judged before it is sent

``route``, ``world``, ``ground`` and ``silk`` need numpy (scipy is used when installed); ``plan``, ``place`` and ``entries``
need nothing beyond the standard library.
"""
