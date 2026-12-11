"""Planning the copper of a board before it is drawn.

    board = pcbgeom.read_board("saved.PcbDoc")                 # parts placed
    router = world.build(board, clearance=0.254, default_width=0.254, widths={"+5V": 1.0})
    router.route_net("SDA")                                    # searched
    router.draw("+5V", TOP, Pen(10, 20).go("E", x=18).go("NE", y=24).points, 1.0)   # drawn by the designer
    report = boardreview.review_board(plan.as_board(board, router), limits)       # judged before it is sent
    change = plan.difference(board, router)                    # what to delete and place on the saved board

``route`` and ``world`` need numpy; ``plan`` needs nothing beyond the standard library.
"""
